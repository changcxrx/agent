"""真实 SQLite 写争用，以及从成员工具、信箱到下游接力的完整链路。"""
import asyncio
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store
from my_agent.subagents.registry import AgentRegistry
from my_agent.teams.message_bus import LEAD, MAX_DELIVERIES
from my_agent.teams.task_board import TaskBoard
from my_agent.web import task_board
from test_subagent import ScriptedModel, call


class BoardTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = AgentRegistry(root)
        self.board = TaskBoard(self.registry)
        self.ids = []
        for name in ["alice", "bob"]:
            uid = self.registry.create(name, "核算", "isolated", 5, lambda: str(uuid4()))["agent_id"]
            self.registry.transition(uid, ("idle",), "queued", name)
            self.registry.transition(uid, ("queued",), "running", name)
            self.ids.append(uid)

    def test_simultaneous_claim_with_independent_connections(self):
        gate = threading.Barrier(2, timeout=5)

        def claim(uid):
            board = TaskBoard(AgentRegistry(self.registry.path.parent))
            revision = board.snapshot()[1]["revision"]
            gate.wait()
            try:
                return board.update(uid, 1, revision, "claim")[0]["owner_id"]
            except ValueError as error:
                return str(error)

        self.board.create("核算", "交付总额")
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(claim, self.ids))
        saved = self.board.snapshot()[1]
        self.assertEqual(saved["revision"], 2)
        self.assertEqual(replies.count(saved["owner_id"]), 1)
        self.assertEqual(sum("版本冲突" in r for r in replies), 1)
        outsider = next(uid for uid in self.ids if uid != saved["owner_id"])
        with self.assertRaises(ValueError):
            self.board.update(outsider, 1, 2, "complete", result="冒领")
        with self.assertRaises(ValueError):
            self.board.update(LEAD, 1, 2, "release")
        self.board.update(saved["owner_id"], 1, 2, "complete", result="35")
        self.assertEqual(self.board.snapshot()[1]["result"], "35")

    def test_multiple_dependencies_failure_retry_and_inputs(self):
        a, b = self.ids
        self.board.create("甲", "核算")
        self.board.create("乙", "复核")
        self.board.create("合计", "汇总", [1, 2], owner="bob")
        self.board.update(a, 1, 1, "claim")
        _, first = self.board.update(a, 1, 2, "complete", result="12")
        self.assertEqual(first, [])
        self.board.update(a, 2, 1, "claim")
        self.board.update(a, 2, 2, "fail", result="暂缺")
        self.assertEqual(self.board.snapshot()[3]["blocked_by"], [2])
        with self.assertRaisesRegex(ValueError, "未完成前置"):
            self.board.update(b, 3, 1, "claim")
        self.board.update(LEAD, 2, 3, "retry")
        self.board.update(a, 2, 4, "claim")
        _, ready = self.board.update(a, 2, 5, "complete", result="23")
        self.assertEqual([t["task_id"] for t in ready], [3])
        with self.assertRaisesRegex(ValueError, "其他成员"):
            self.board.update(a, 3, 1, "claim")
        card, _ = self.board.update(b, 3, 1, "claim")
        self.assertEqual([i["result"] for i in card["inputs"]], ["12", "23"])

    def test_dag_and_unauthorized_changes_rollback(self):
        for title, deps in [("A", []), ("B", [1]), ("C", [2])]:
            self.board.create(title, "交付", deps)
        before = self.board.snapshot()
        for bad in ([1], [3], [99], [2, 2]):
            with self.assertRaises(ValueError):
                self.board.update(LEAD, 1, 1, "set_dependencies", depends_on=bad)
        with self.assertRaises(ValueError):
            self.board.update(self.ids[1], 1, 1, "assign", owner="alice")
        self.assertEqual(before, self.board.snapshot())
        _, ready = self.board.update(LEAD, 3, 1, "set_dependencies", depends_on=[])
        self.assertEqual([r["task_id"] for r in ready], [3])

    def test_interrupt_preserves_owner_until_release_and_blocks_stale_result(self):
        a, b = self.ids
        self.board.create("对账", "复核")
        self.board.update(a, 1, 1, "claim")
        self.registry.recover()
        reopened = TaskBoard(AgentRegistry(self.registry.path.parent))
        self.assertEqual(reopened.snapshot()[1]["owner_id"], a)
        with self.assertRaisesRegex(ValueError, "未交付"):
            self.registry.transition(a, ("interrupted",), "stopped")
        reopened.update(LEAD, 1, 2, "release")
        reopened.update(LEAD, 1, 3, "assign", owner="bob")
        self.registry.transition(a, ("interrupted",), "queued", "new")
        self.registry.transition(a, ("queued",), "running", "new")
        with self.assertRaisesRegex(ValueError, "版本冲突"):
            reopened.update(a, 1, 2, "complete", result="过时")
        self.assertEqual(reopened.snapshot()[1]["owner_id"], b)


class BoardFlowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "ROOT", root))
        self.enterContext(patch("my_agent.context.manager.window", return_value=32000))
        self.uid = store.create()
        self.log = self.enterContext(store.session(self.uid))

    def parent(self, replies):
        agent = Manus(ScriptedModel(replies), task_slots=asyncio.Semaphore(1))
        agent.journal = self.log
        self.addAsyncCleanup(agent.background.close)
        return agent

    async def invoke(self, agent, tool, **kwargs):
        return json.loads(await agent.tools[tool].ainvoke(kwargs))

    async def test_open_claim_auto_wakes_dependent_with_one_slot(self):
        def update(key, action, rev, result=""):
            return call("team_task_update", task_id=key, action=action, expected_revision=rev, result=result)
        agent = self.parent([AIMessage(content="就绪"),
                             call("team_task_list", available_only=True),
                             update(1, "claim", 1), update(1, "complete", 2, "35"), AIMessage(content="提交"),
                             update(2, "claim", 1), update(2, "complete", 2, "42"), AIMessage(content="已核对")])
        await self.invoke(agent, "spawn_agent", name="checker", prompt="准备")
        await agent.background.drain()
        await self.invoke(agent, "team_task_create", title="上游", description="算出合计")
        await self.invoke(agent, "team_task_create", title="复核", description="加7", depends_on=[1], owner="checker")
        self.assertEqual(len(agent.bus.mailbox.read()), 0)
        self.assertEqual(task_board(UUID(self.uid))[1]["blocked_by"], [1])
        await self.invoke(agent, "spawn_agent", name="calc", prompt="自主领取开放任务")
        await asyncio.wait_for(agent.background.drain(), 5)
        self.assertEqual(agent.teammates.resolve("checker")["runs"], 2)
        self.assertEqual([(x["owner"], x["result"]) for x in task_board(UUID(self.uid))],
                         [("calc", "35"), ("checker", "42")])
        notes = agent.bus.mailbox.read()
        self.assertEqual([(n["sender"],n["recipient"]) for n in notes], [("@board", "checker")])
        self.assertTrue(notes[0]["delivered_at"])
        calls = agent.context.raw_model.calls
        self.assertNotIn("team_task_create", calls[0][0])
        self.assertEqual([r["task_id"] for r in json.loads(calls[2][1][-1].content)], [1])
        self.assertEqual(json.loads(calls[-2][1][-1].content)["inputs"][0]["result"], "35")
        self.assertEqual(task_board(UUID(store.create())), [])
        self.log.rotate("新摘要")
        self.assertEqual(len(await self.invoke(self.parent([]), "team_task_list")), 2)

    async def test_notification_failure_preserves_card(self):
        agent = self.parent([AIMessage(content="就绪")])
        await self.invoke(agent, "spawn_agent", name="worker", prompt="准备")
        await agent.background.drain()
        agent.bus.count = MAX_DELIVERIES
        card = await self.invoke(agent, "team_task_create", title="待通知", description="复核", owner="worker")
        self.assertTrue(card["warnings"])
        self.assertEqual(task_board(UUID(self.uid))[0]["owner"], "worker")
        self.assertEqual(agent.teammates.resolve("worker")["runs"], 1)
