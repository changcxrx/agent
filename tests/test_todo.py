import tempfile
from uuid import uuid4
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store


def task(status, description):
    return dict(name="核对数字", status=status, description=description)


def call(action, status, description):
    args = dict(action=action, tasks=[task(status, description)])
    if action == "create":
        args["goal"] = "统计年度总数"
    return AIMessage(content="", tool_calls=[dict(id=str(uuid4()), name="todo", args=args)])


class TodoTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "ROOT", Path(directory)))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))
        self.enterContext(patch("my_agent.context.manager.window", return_value=16000))
        self.uid = store.create()
        self.model = Mock()
        self.model.bind_tools.return_value = self.model

    async def test_long_task_and_completion(self):
        responses = [call("create", "待开始", "原始计划")]
        responses.extend(call("update", "进行中", f"核对第{i}项") for i in range(10))
        responses.extend([call("update", "完成", "合计正确"), AIMessage(content="完成核对")])
        self.model.ainvoke = AsyncMock(side_effect=responses)
        with store.session(self.uid) as log:
            agent = Manus(self.model)
            agent.journal = log
            self.assertEqual(convert_to_openai_tool(agent.tools["todo"])["function"]["name"], "todo")
            self.assertEqual(await agent.run("统计"), "完成核对")
            self.assertFalse((log.path / "todo.json").exists())
            sent = self.model.ainvoke.call_args_list
            self.assertIn("核对第9项", sent[-2].args[0][0].content)
            self.assertNotIn("原始计划", str(sent[-1].args[0]))
            self.assertNotIn("当前活动计划", sent[-1].args[0][0].content)
            self.assertIn("原始计划", log.file.read_text())

    async def test_pause_resume_and_compression(self):
        self.model.ainvoke = AsyncMock(side_effect=[
            call("create", "进行中", "待核实"),
            call("update", "失败", "缺少三月数据"), AIMessage(content="请提供数据")])
        with store.session(self.uid) as log:
            agent = Manus(self.model)
            agent.journal = log
            self.assertIn("缺少三月数据", await agent.run("统计"))
            log.rotate("仅存历史摘要")
        with store.session(self.uid) as log:
            agent = Manus(self.model)
            agent.journal = log
            self.model.ainvoke.side_effect = [
                call("update", "进行中", "重新核实"), AIMessage(content="尝试结束"),
                call("update", "完成", "已核实"), AIMessage(content="汇总完毕")]
            with patch("my_agent.context.manager.summarize", AsyncMock(return_value="摘要")), patch(
                "my_agent.context.manager.estimate", side_effect=[15000, 500, 500, 500, 500, 500]
            ):
                self.assertEqual(await agent.run("补数据"), "汇总完毕")
            self.assertIn("缺少三月数据", self.model.ainvoke.call_args_list[3].args[0][0].content)
            self.assertTrue(log.rotated)

    async def test_partial_update_and_limit(self):
        agent = Manus(self.model, max_steps=2)
        create = call("create", "进行中", "计算总数")
        create.tool_calls[0]["args"]["tasks"].append(
            dict(name="复核", status="待开始", description="核对明细")
        )
        self.model.ainvoke = AsyncMock(side_effect=[create, call("update", "完成", "已计算")])
        with store.session(self.uid) as log:
            agent.journal = log
            reply = await agent.run("核算")
            self.assertIn("达到最大步数", reply)
            self.assertIn("复核", reply)
            self.assertEqual([t.status for t in agent.todo.plan.tasks], ["完成", "待开始"])
            before = (log.path / "todo.json").read_bytes()
            with self.assertRaises(ValueError):
                await agent.tools["todo"].ainvoke(dict(action="update", tasks=[
                    dict(name="复核", status="异常", description="异常")
                ]))
            self.assertEqual((log.path / "todo.json").read_bytes(), before)

