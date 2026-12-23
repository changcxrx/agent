import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store
from my_agent.tools import results


class ResultTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "ROOT", directory / "sessions"))
        self.enterContext(patch.object(results, "RESULT_DIR", directory / "tool_result"))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))
        self.enterContext(patch("my_agent.context.manager.window", return_value=8192))
        self.enterContext(patch("my_agent.context.compression.window", return_value=8192))
        self.uid = store.create()

    def test_boundary(self):
        with patch.object(results, "window", return_value=8192), patch.object(results, "count", side_effect=[1228, 1229]):
            self.assertEqual(results.context_content("原文", "id", self.uid), "原文")
            self.assertFalse(results.RESULT_DIR.exists())
            self.assertIn("工具结果外置", results.context_content("长文", "id", self.uid))

    async def test_archive_reload_read_and_summary(self):
        original = " x" * 20001 + "最后一行"

        @tool
        def large_output() -> str:
            """返回一份大文本。"""
            return original

        model = Mock()
        model.bind_tools.return_value = model
        model.ainvoke = AsyncMock(side_effect=[
            AIMessage(content="", tool_calls=[dict(name="large_output", args={}, id="id1")]),
            AIMessage(content="收到"), AIMessage(content="继续"), AIMessage(content="摘要")
        ])
        with store.session(self.uid) as log:
            agent = Manus(model, [large_output])
            agent.journal = log
            self.assertEqual(await agent.run("测试"), "收到")
            file, = results.RESULT_DIR.glob("*.md")
            self.assertEqual(file.read_text(), original)
            self.assertEqual(list(store.rows(log.file))[2]["content"], original)
            self.assertFalse(log.rotated)
            await agent.run("继续")
            for call in model.ainvoke.call_args_list[1:3]:
                message, = [m for m in call.args[0] if isinstance(m, ToolMessage)]
                self.assertEqual(message.tool_call_id, "id1")
                self.assertIn(str(file), message.content)
                self.assertNotIn("最后一行", message.content)
            reader = agent.tools["read_tool_result"]
            first = await reader.ainvoke({"path": str(file), "limit": 10})
            self.assertIn("offset=10", first)
            last = await reader.ainvoke({"path": str(file), "offset": 40002})
            self.assertTrue(last.endswith("最后一行"))
            with self.assertRaises(ValueError):
                await reader.ainvoke({"path": str(log.file)})
            with self.assertRaises(ValueError):
                results.make_reader(lambda: "other").invoke({"path": str(file)})
            original_file = log.file
            before = original_file.read_bytes()
            self.assertEqual(await agent.context.compact_session(log), "摘要")
            prompt = model.ainvoke.call_args.args[0][-1].content
            self.assertIn(str(file), prompt)
            self.assertNotIn("最后一行", prompt)
            self.assertEqual(before, original_file.read_bytes())
            self.assertEqual(list(results.RESULT_DIR.glob("*.md")), [file])
