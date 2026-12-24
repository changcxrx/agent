import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from langchain_core.messages import AIMessage

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store
from my_agent.teams.teammate_manager import recover_members
from my_agent.web import members
from test_subagent import ScriptedModel


class MemberTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "ROOT", Path(tmp)))
        self.enterContext(patch("my_agent.context.manager.window", return_value=16000))
        self.uid = store.create()

    def parent(self, slots=None, session_id=None):
        model = ScriptedModel([AIMessage(content="35"), AIMessage(content="42")])
        agent = Manus(model, task_slots=slots)
        agent.journal = store.Journal(store.ROOT / (session_id or self.uid))
        self.addAsyncCleanup(agent.background.close)
        return agent, model

    async def invoke(self, agent, tool, **args):
        return json.loads(await agent.tools[tool].ainvoke(args))

    async def start_member(self, agent):
        return await self.invoke(agent, "spawn_agent", name="calc", role="计算员", prompt="12+23")

    async def test_idle_then_wake_from_new_parent(self):
        slots = asyncio.Semaphore(1)
        first, model = self.parent(slots)
        receipt = await self.start_member(first)
        await self.invoke(first, "wait_agent")
        self.assertTrue(first.background.jobs[receipt["agent_id"]].worker.done())
        self.assertFalse(slots.locked())
        self.assertEqual(len(model.calls), 1)
        await first.background.close()
        second, model = self.parent(slots)
        roster = await self.invoke(second, "list_agents")
        self.assertEqual(roster, members(UUID(self.uid)))
        self.assertEqual(roster[0]["status"], "idle")
        job = await self.invoke(second, "wake_agent", name="CALC", prompt="再加7")
        await self.invoke(second, "wait_agent")
        self.assertEqual(job["agent_id"], receipt["agent_id"])
        self.assertNotEqual(job["job_id"], receipt["job_id"])
        names, sent = model.calls[0]
        self.assertNotIn("spawn_agent", names)
        self.assertIn("计算员", sent[0].content)
        self.assertEqual([m.content for m in sent[1:]], ["12+23", "35", "再加7"])
        self.assertEqual(members(UUID(self.uid))[0]["runs"], 2)

    async def test_shutdown_cannot_be_bypassed_and_names_are_scoped(self):
        parent, _ = self.parent()
        uid = (await self.start_member(parent))["agent_id"]
        await self.invoke(parent, "wait_agent")
        other, _ = self.parent(session_id=store.create())
        with self.assertRaises(ValueError):
            await self.invoke(other, "wake_agent", name=uid, prompt="继续")
        with self.assertRaises(ValueError):
            await self.start_member(parent)
        stopped = await self.invoke(parent, "shutdown_agent", name="calc")
        self.assertEqual(stopped["status"], "stopped")
        await parent.background.close()
        for tool, key in [("wake_agent", "name"), ("task", "agent_id"), ("resume_agent", "agent_id")]:
            with self.assertRaisesRegex(ValueError, "已关闭"):
                await self.invoke(parent, tool, **{key: uid}, prompt="继续")
        new = await self.start_member(parent)
        await self.invoke(parent, "wait_agent")
        self.assertNotEqual(new["agent_id"], uid)
        self.assertEqual(parent.teammates.resolve("calc")["agent_id"], new["agent_id"])
        self.assertEqual(parent.teammates.resolve(uid)["status"], "stopped")
        self.assertEqual(len(await self.invoke(parent, "task")), 2)

    async def test_busy_cancel_and_retry_by_id(self):
        slots = asyncio.Semaphore(0)
        agent, _ = self.parent(slots)
        uid = (await self.start_member(agent))["agent_id"]
        resolve = agent.teammates.resolve
        self.assertEqual(resolve(uid)["status"], "queued")
        with self.assertRaises(ValueError):
            await self.invoke(agent, "shutdown_agent", name="calc")
        with self.assertRaises(ValueError):
            await self.invoke(agent, "wake_agent", name="calc", prompt="再试")
        await self.invoke(agent, "interrupt_agent", agent_id=uid)
        self.assertEqual(resolve(uid)["status"], "interrupted")
        agent.background.deliver(lambda message: None)
        slots.release()
        await self.invoke(agent, "resume_agent", agent_id=uid, prompt="重新核对")
        await self.invoke(agent, "wait_agent")
        self.assertEqual(resolve(uid)["status"], "idle")

    async def test_failure_then_retry(self):
        agent, _ = self.parent()
        with patch("my_agent.tools.task.GeneralSubAgent.run", side_effect=RuntimeError("模拟失败")):
            await self.start_member(agent)
            await self.invoke(agent, "wait_agent")
        self.assertEqual(agent.teammates.resolve("calc")["status"], "failed")
        agent.background.deliver(lambda message: None)
        await self.invoke(agent, "wake_agent", name="calc", prompt="重试")
        await self.invoke(agent, "wait_agent")
        self.assertEqual(agent.teammates.resolve("calc")["status"], "idle")

    async def test_recover_only_abandoned_jobs_and_reject_stale_write(self):
        agent, _ = self.parent()
        uid = (await self.start_member(agent))["agent_id"]
        await self.invoke(agent, "wait_agent")
        registry = agent.teammates.registry
        recover_members()
        self.assertEqual(registry.find(uid)["status"], "idle")
        registry.transition(uid, ("idle",), "queued", "new")
        registry.transition(uid, ("queued",), "running", "new")
        with self.assertRaises(ValueError):
            registry.transition(uid, ("running",), "idle", "old")
        with store.session(self.uid):
            recover_members()
            self.assertEqual(registry.find(uid)["status"], "running")
        recover_members()
        self.assertEqual(registry.find(uid)["status"], "interrupted")
        self.assertIsNone(registry.find(uid)["job_id"])

    async def test_member_limit_is_independent_of_slots(self):
        agent, _ = self.parent(asyncio.Semaphore(0))
        for i in range(5):
            await self.invoke(agent, "spawn_agent", name=str(i), prompt="排队")
        with self.assertRaisesRegex(ValueError, "最多"):
            await self.start_member(agent)
        self.assertEqual(len(await self.invoke(agent, "task")), 5)
