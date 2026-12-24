"""用事件控制父子执行顺序，不用耗时猜测是否并发。"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store
from my_agent.monitor import events, track
from test_subagent import ScriptedModel, call


class BackgroundTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "ROOT", Path(tmp)))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))
        self.enterContext(patch("my_agent.context.manager.window", return_value=16000))
        self.log = self.enterContext(store.session(store.create()))

    async def test_parent_works_before_child_returns(self):
        started, independent, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def work(child, prompt):
            started.set()
            await independent.wait()
            await release.wait()
            return "子任务结论"

        @tool
        async def parent_work() -> str:
            """只能由主智能体调用的独立步骤。"""
            await started.wait()
            independent.set()
            return "主任务结论"

        model = ScriptedModel([call("spawn_agent", prompt="研究", context_mode="fork"),
                               call("parent_work"), AIMessage(content="未核对的草稿"),
                               AIMessage(content="汇总结果")])
        agent = Manus(model, [parent_work])
        agent.journal = self.log
        stream = asyncio.Queue()
        token = events.set(stream)
        self.addCleanup(events.reset, token)
        with patch("my_agent.tools.task.GeneralSubAgent.run", work):
            async def main():
                with track("请并发",None):
                    return await agent.run("请并发")
            run = asyncio.create_task(main())
            try:
                async with asyncio.timeout(4):
                    while True:
                        event = await stream.get()
                        if event.get("state") == "等待后台结果":
                            break
                self.assertTrue(independent.is_set())
                self.assertFalse(run.done())
            finally:
                release.set()
                self.assertEqual(await asyncio.wait_for(run, 4), "汇总结果")
        sent = model.calls[-1][1]
        self.assertIn("主任务结论",str(sent))
        self.assertEqual(sum("子任务结论" in m.text for m in sent),1)
        self.assertEqual(sum(m.name == "background_result" for m in self.log.load()),1)
        self.assertEqual([m["content"] for m in self.log.transcript()], ["请并发","汇总结果"])
        self.assertNotIn("未核对的草稿", self.log.file.read_text())
        tail = [stream.get_nowait() for _ in range(stream.qsize())]
        self.assertNotIn("未核对的草稿", str(tail))
        self.assertEqual([t["name"] for t in tail[-1]["tools"]], ["spawn_agent", "parent_work"])
        self.assertFalse(agent.background.jobs)

    async def test_controls_resume_and_cancel(self):
        slots = asyncio.Semaphore(0)
        model = ScriptedModel([AIMessage(content="恢复成功")])
        agent = Manus(model,task_slots=slots)
        agent.journal = self.log
        tools = agent.tools
        self.addAsyncCleanup(agent.background.close)
        receipt = json.loads(await tools["spawn_agent"].ainvoke(dict(prompt="任务",
                             context_mode="selective",context_summary="WSL")))
        args = {"agent_id":receipt["agent_id"]}
        self.assertEqual(json.loads(await tools["agent_status"].ainvoke(args))[0]["status"],"queued")
        with self.assertRaises(ValueError):
            await tools["task"].ainvoke(dict(**args,prompt="抢占"))
        self.assertEqual(json.loads(await tools["interrupt_agent"].ainvoke(args))["status"],"cancelled")
        agent.background.deliver(agent.record)
        self.assertIn("cancelled",agent.messages[-1].text)
        slots.release()
        again = json.loads(await tools["resume_agent"].ainvoke(dict(**args,prompt="继续")))
        self.assertNotEqual(again["job_id"],receipt["job_id"])
        await tools["wait_agent"].ainvoke(args)
        agent.background.deliver(agent.record)
        self.assertIn("恢复成功",agent.messages[-1].text)
        self.assertIn("WSL",str(model.calls[0]))
        with self.assertRaises(ValueError):
            await Manus(model).tools["agent_status"].ainvoke(args)

    async def test_failure_and_wait_any(self):
        gate = asyncio.Event()
        async def work(child, prompt):
            if prompt == "失败":
                raise RuntimeError("模拟错误")
            await gate.wait()
            return "完成"

        agent = Manus(ScriptedModel([]))
        agent.journal = self.log
        self.addAsyncCleanup(agent.background.close)
        with patch("my_agent.tools.task.GeneralSubAgent.run", work):
            for name in ["慢","失败"]:
                await agent.tools["spawn_agent"].ainvoke({"prompt":name})
            done = json.loads(await asyncio.wait_for(agent.tools["wait_agent"].ainvoke({}), 2))
            self.assertEqual([d["status"] for d in done], ["failed"])
            agent.background.deliver(agent.record)
            self.assertIn("failed",agent.messages[-1].text)
            gate.set()
            await agent.tools["wait_agent"].ainvoke({})
            agent.background.deliver(agent.record)
            self.assertIn("完成",agent.messages[-1].text)
            self.assertFalse(agent.background.pending())

    async def test_parent_failure_cancels_workers(self):
        stopped = asyncio.Event()
        async def work(child, prompt):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        model = ScriptedModel([call("spawn_agent",prompt="工作")])
        agent = Manus(model)
        agent.journal = self.log
        with patch("my_agent.tools.task.GeneralSubAgent.run",work):
            with self.assertRaises(RuntimeError):
                await asyncio.wait_for(agent.run("触发主模型异常"), 3)
        self.assertTrue(stopped.is_set())
        self.assertFalse(agent.background.jobs)
