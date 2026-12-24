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
from my_agent.subagents.context_policy import build_seed
from my_agent.teams.message_bus import LEAD, MAX_DELIVERIES
from my_agent.web import mail
from test_subagent import ScriptedModel, call


class MailTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "ROOT", Path(tmp)))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))
        self.enterContext(patch("my_agent.context.manager.window", return_value=32000))
        self.uid = store.create()
        self.log = self.enterContext(store.session(self.uid))

    def parent(self, replies, slots=None):
        agent = Manus(ScriptedModel(replies), task_slots=slots)
        agent.journal = self.log
        self.addAsyncCleanup(agent.background.close)
        return agent

    async def invoke(self, agent, tool, **args):
        return json.loads(await agent.tools[tool].ainvoke(args))

    async def spawn(self, agent, name):
        receipt = await self.invoke(agent, "spawn_agent", name=name, prompt="第一次工作")
        return receipt["agent_id"]

    def child_log(self, uid):
        return store.Journal(self.log.path / "subagents" / uid)

    async def test_peer_wakes_idle_with_one_slot_and_preserves_both_results(self):
        agent = self.parent([AIMessage(content="前次结果"),
                             call("send_message", to="calc", message="数据为35"),
                             AIMessage(content="发送完成"),
                             call("send_message", to=LEAD, message="确认35"),
                             AIMessage(content="后次结果")], asyncio.Semaphore(1))
        calc = await self.spawn(agent, "calc")
        await agent.background.drain()
        sender = await self.spawn(agent, "backend")
        await asyncio.wait_for(agent.background.drain(), 4)
        self.assertEqual(agent.teammates.resolve(calc)["runs"], 2)
        self.assertEqual(agent.teammates.resolve(calc)["status"], "idle")
        self.assertEqual(agent.teammates.resolve(sender)["runs"], 1)
        agent.background.deliver(agent.record)
        agent.bus.deliver(LEAD, agent)
        replies = [m.content for m in agent.messages if m.name == "background_result"]
        self.assertEqual(len(replies), 3)
        self.assertIn("前次结果", replies[0])
        self.assertIn("后次结果", str(replies))
        self.assertEqual(agent.messages[-1].name, "team_message")
        self.assertIn("确认35", agent.messages[-1].content)
        self.assertEqual(list(self.log.transcript()), [])
        notes = [m for m in self.child_log(calc).load() if m.name == "team_message"]
        self.assertEqual(len(notes), 1)
        self.assertIn(sender, notes[0].text)
        self.assertIn("数据为35", notes[0].text)
        self.assertNotIn("数据为35", str(agent.messages))
        self.assertTrue(all(m["delivered_at"] for m in mail(UUID(self.uid))))
        names, context = agent.context.raw_model.calls[-1]
        self.assertIn("前次结果", str(context))
        self.assertIn("list_agents", names)
        self.assertFalse({"wake_agent", "shutdown_agent", "spawn_agent"} & names)

    async def test_mail_during_final_answer_is_delivered_in_order(self):
        agent = self.parent([])
        started, release = asyncio.Event(), asyncio.Event()
        seen = []

        async def model(child, messages):
            seen.append(messages)
            if len(seen) == 1:
                started.set()
                await release.wait()
                return AIMessage(content="过时答案")
            return AIMessage(content="新答案")

        with patch("my_agent.subagents.general.GeneralSubAgent.call_model", model):
            uid = await self.spawn(agent, "alice")
            await asyncio.wait_for(started.wait(), 3)
            for body in ["先收第一条", "再收第二条"]:
                receipt = await self.invoke(agent, "send_message", to=uid, message=body)
                self.assertTrue(receipt[0]["accepted"])
            self.assertEqual(len(agent.bus.mailbox.read(uid)), 2)
            release.set()
            await agent.background.drain()
        self.assertEqual(agent.teammates.resolve(uid)["runs"], 1)
        self.assertEqual(len(seen), 2)
        self.assertIn("第一条", seen[-1][-2].content)
        self.assertIn("第二条", seen[-1][-1].content)
        self.assertNotIn("过时答案", str(self.child_log(uid).load()))
        self.assertFalse(agent.bus.mailbox.read(uid))

    async def test_broadcast_and_scope_and_quota(self):
        agent = self.parent([], asyncio.Semaphore(0))
        a = await self.spawn(agent, "a")
        b = await self.spawn(agent, "b")
        receipts = await self.invoke(agent, "send_message", to="*", message="更新")
        self.assertEqual(len(receipts), 2)
        self.assertNotEqual(receipts[0]["message_id"], receipts[1]["message_id"])
        self.assertEqual(len(agent.bus.mailbox.read(a)), 1)
        self.assertEqual(len(agent.bus.mailbox.read(b)), 1)
        agent.bus.count = MAX_DELIVERIES - 1
        with self.assertRaises(ValueError):
            await self.invoke(agent, "send_message", to="*", message="超限")
        self.assertEqual(len(mail(UUID(self.uid))), 2)
        with self.assertRaises(ValueError):
            await self.invoke(agent, "send_message", to=LEAD, message="自发")
        other = self.parent([])
        other.journal = store.Journal(store.ROOT / store.create())
        with self.assertRaises(ValueError):
            await self.invoke(other, "send_message", to=a, message="跨会话")
        await self.invoke(agent, "interrupt_agent", agent_id=a)
        with self.assertRaises(ValueError):
            await self.invoke(agent, "shutdown_agent", name="a")
        self.assertEqual(len(other.bus.mailbox.read()), 0)

    async def test_manual_recovery_and_duplicate_ack(self):
        agent = self.parent([], asyncio.Semaphore(0))
        uid = await self.spawn(agent, "calc")
        await self.invoke(agent, "send_message", to="calc", message="待恢复的消息")
        await agent.background.close()
        other = self.parent([AIMessage(content="恢复完成")])
        self.assertEqual(len(other.bus.mailbox.read(uid)), 1)
        await self.invoke(other, "wake_agent", name="calc", prompt="继续")
        await other.background.drain()
        self.assertFalse(other.bus.mailbox.read(uid))
        self.assertIn("待恢复的消息", str(other.context.raw_model.calls))
        row = mail(UUID(self.uid))[0]
        with other.teammates.registry.connection(True) as db:
            db.execute("UPDATE mail SET delivered_at=NULL WHERE message_id=?", (row["message_id"],))
        again = self.parent([AIMessage(content="再次检查")])
        await self.invoke(again, "wake_agent", name="calc", prompt="核实")
        await again.background.drain()
        self.assertEqual(sum(m.name == "team_message" for m in self.child_log(uid).load()), 1)
        await self.invoke(again, "shutdown_agent", name="calc")
        with self.assertRaises(ValueError):
            await self.invoke(again, "send_message", to=uid, message="已关闭")

    async def test_lead_receives_team_message_before_model_and_selective_skips_it(self):
        agent = self.parent([AIMessage(content="原先的结果")])
        await self.spawn(agent, "calc")
        await agent.background.drain()
        await agent.background.close()
        follow = self.parent([call("send_message", to="calc", message="请报告"),
                              call("wait_agent"), AIMessage(content="汇总")])
        # 父子协程的模型回复彼此独立，避免依赖事件循环的先后顺序。
        follow.context.raw_model = ScriptedModel([call("send_message", to="@lead", message="独立报告"),
                                                   AIMessage(content="任务结束")])
        self.assertEqual(await follow.run("继续处理"), "汇总")
        prompt = follow.context.decision_input
        self.assertEqual(sum(m.name == "team_message" for m in prompt), 1)
        self.assertIn("独立报告", str(prompt))
        seed = build_seed(follow.context, "selective", "", [1])
        self.assertIn("继续处理", seed[0].text)
        self.assertNotIn("独立报告", seed[0].text)
        self.assertEqual([m["content"] for m in self.log.transcript()], ["继续处理", "汇总"])
