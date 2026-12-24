"""模拟新实例接管、模型故障以及外部副作用和本地写入的间隙。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store
from my_agent.web import app
from my_agent.workflows import runtime
from my_agent.workflows.job_log import JobLog
from test_subagent import ScriptedModel, call


class GraphTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "ROOT", root))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))
        self.uid = store.create()
        self.folder = root / self.uid

    def agent(self, replies, tools=()):
        a = Manus(ScriptedModel(replies), tools)
        a.journal = store.Journal(self.folder)
        return a

    async def checkpoint(self):
        info = await runtime.status(self.folder)
        self.assertTrue(info["resumable"])
        return info["checkpoint_id"]

    async def test_pause_before_fork_restores_original_decision_and_history(self):
        first = self.agent([call("task", prompt="子任务", context_mode="fork")])
        self.assertIsNone(await first.run("父任务", pause=True))
        self.assertEqual(first.workflow["status"], "paused")
        self.assertEqual(first.workflow["tools"], ["task"])
        self.assertEqual([r["role"] for r in store.rows(first.journal.file)], ["user"])
        saved = await self.checkpoint()
        second = self.agent([AIMessage(content="子结果"), AIMessage(content="汇总")])
        self.assertEqual(await second.run("", resume=saved), "汇总")
        self.assertIn("父任务", str(second.context.raw_model.calls[0][1]))
        self.assertEqual(second.round_number, 2)
        self.assertEqual(len(list(second.journal.transcript())), 2)
        with self.assertRaises(store.SessionError):
            await self.agent([]).run("", resume=saved)

    async def test_model_failure_after_tool_and_resume_does_not_repeat(self):
        first = self.agent([call("add", a=1, b=2)])
        with self.assertRaises(RuntimeError):
            await first.run("算一次")
        info = await runtime.status(self.folder)
        self.assertEqual(info["next"], ["think"])
        self.assertEqual(info["step"], 1)
        second = self.agent([AIMessage(content="三")])
        self.assertEqual(await second.run("", resume=info["checkpoint_id"]), "三")
        self.assertEqual(second.round_number, 2)
        self.assertEqual([m.type for m in second.messages], ["system","human","ai","tool","ai"])
        self.assertEqual(second.messages[-2].text, "3.0")

    async def test_crash_after_result_before_graph_commit(self):
        first = self.agent([call("add", a=8, b=1)])
        with patch.object(first, "after_tools", side_effect=RuntimeError("模拟异常")):
            with self.assertRaises(RuntimeError):
                await first.run("求和")
        second = self.agent([AIMessage(content="九")])
        with patch.object(second, "act", side_effect=AssertionError("不得重新执行")):
            self.assertEqual(await second.run("", resume=await self.checkpoint()), "九")
        self.assertEqual(second.messages[-2].text, "9.0")

    async def test_unconfirmed_side_effect_never_replayed(self):
        effects = []
        @tool
        async def count_once() -> str:
            """记录一次外部操作。"""
            effects.append(1)
            return "done"

        first = self.agent([call("count_once")], [count_once])
        append = first.journal.append

        def fail_write(message):
            if isinstance(message, ToolMessage):
                raise OSError("模拟结果落盘失败")
            append(message)

        with patch.object(first.journal, "append", fail_write):
            with self.assertRaises(OSError):
                await first.run("执行一次")
        second = self.agent([], [count_once])
        reply = await second.run("", resume=await self.checkpoint())
        self.assertIn("结果未知", reply)
        self.assertEqual(second.workflow["status"], "uncertain")
        self.assertEqual(effects, [1])
        self.assertEqual(len(second.context.raw_model.calls), 0)

    async def test_background_receipts_recovered_once(self):
        with self.assertRaises(RuntimeError):
            await self.agent([]).run("任务")
        info = await runtime.status(self.folder)
        second = self.agent([AIMessage(content="核对完毕")])
        second.journal.turn_id = info["turn_id"]
        jobs = JobLog(second.journal)
        jobs.append(dict(job_id="a", status="completed", result="可用结果"))
        jobs.append(dict(job_id="b", status="queued"))
        await second.run("", resume=info["checkpoint_id"])
        notes = [m for m in second.messages if m.name == "background_result"]
        self.assertEqual(len(notes), 2)
        self.assertIn("可用结果", notes[0].text)
        self.assertIn("interrupted", notes[1].text)
        self.assertFalse(jobs.recover(second))


class WorkflowApiTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "ROOT", root))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))
        self.enterContext(patch("my_agent.web.load_mcp_tools", AsyncMock(return_value=[])))
        self.model = ScriptedModel([call("add", a=1, b=2), AIMessage(content="结果")])
        self.enterContext(patch("my_agent.web.create_chat_model", return_value=self.model))
        self.client = self.enterContext(TestClient(app))
        self.uid = store.create()
        self.url = "/api/sessions/" + self.uid

    def send(self, **params):
        return self.client.post("/api/chat", json=dict(session_id=self.uid, **params))

    def pause(self):
        result = self.send(message="计算", pause_before_tools=True).json()
        self.assertIsNone(result["reply"])
        self.assertEqual(result["workflow"]["status"], "paused")
        return result["workflow"]["checkpoint_id"]

    def test_resume_isolated_and_guarded(self):
        key = self.pause()
        self.assertEqual(self.client.get(self.url + "/workflow").json()["checkpoint_id"], key)
        self.assertEqual(self.send(message="覆盖").status_code, 409)
        self.assertEqual(self.client.post(self.url + "/compact").status_code, 409)
        self.assertEqual(self.send(resume="wrong").status_code, 409)
        self.assertEqual(self.send(resume=key).json()["reply"], "结果")
        self.assertEqual(self.send(resume=key).status_code, 409)
        self.assertEqual(self.client.get(self.url + "/workflow").json()["status"], "completed")
        history = self.client.get(self.url).json()
        self.assertEqual([m["content"] for m in history], ["计算", "结果"])
        self.assertEqual(len(history[0]["monitor"]), 2)

    def test_abandon_without_execution_then_new_turn(self):
        key = self.pause()
        result = self.client.post(self.url + "/abandon", json={"checkpoint_id":key}).json()
        self.assertFalse(result["resumable"])
        self.assertEqual(result["status"], "abandoned")
        self.assertEqual(self.send(message="新任务").json()["reply"], "结果")
        self.assertFalse(any(m.type == "tool" for m in self.model.calls[-1][1]))
