import unittest
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from my_agent.web import app
from my_agent.agent.base import BaseAgent

class EchoAgent(BaseAgent):
    async def step(self):
        return self.messages[-2].content

class HistoryTest(unittest.IsolatedAsyncioTestCase):
    async def test_previous_message_is_available(self):
        agent = EchoAgent("system")
        self.assertEqual(await agent.run("现在的问题", [{"role": "assistant", "content": "之前的回答"}]), "之前的回答")
        self.assertEqual(len(agent.messages), 3)

import tempfile
from pathlib import Path
from unittest.mock import Mock
from langchain_core.messages import AIMessage
from my_agent.memory.short_term import store


class WebTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(store, "ROOT", Path(folder.name)))
        self.client = self.enterContext(TestClient(app))
        self.uid = self.client.post("/api/sessions").json()["id"]
        self.url = "/api/sessions/" + self.uid
        self.model = Mock()
        self.model.bind_tools.return_value = self.model
        self.model.ainvoke = AsyncMock()
        self.enterContext(patch("my_agent.web.create_chat_model", return_value=self.model))
        self.enterContext(patch("my_agent.web.load_mcp_tools", AsyncMock(return_value=[])))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content": ""}))

    def send(self, text):
        return self.client.post("/api/chat", json={"message": text, "session_id": self.uid})

    def test_history_and_rotation(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.send(" ").status_code, 422)
        self.model.ainvoke.side_effect = [
            AIMessage(content="", tool_calls=[dict(name="add", args={"a":1,"b":2}, id="x")]),
            AIMessage(content="3"), AIMessage(content=""), AIMessage(content="摘要内容"),
            AIMessage(content="继续")]
        self.assertEqual(self.send("算一下").json()["reply"], "3")
        files = lambda: store.segments(store.ROOT / self.uid)
        original = files()[0].read_bytes()
        self.assertEqual([r["role"] for r in store.rows(files()[0])], ["user","assistant","tool","assistant"])
        self.assertEqual(self.client.post(self.url + "/compact").status_code, 409)
        self.assertEqual(len(files()), 1)
        response = self.client.post(self.url + "/compact")
        self.assertEqual(response.status_code, 200)
        reports = response.json()["contexts"]
        self.assertEqual([r["mode"] for r in reports], ["summary", "manual"])
        self.assertEqual(self.client.get(self.url).json()[0]["contexts"][-2:],reports)
        self.assertEqual(self.send("下一步").status_code, 200)
        self.assertEqual(files()[0].read_bytes(), original)
        sent = self.model.ainvoke.call_args.args[0]
        self.assertIn("摘要内容", sent[1].content)
        self.assertEqual(len(sent), 3)
        self.assertEqual(len(self.client.get(self.url).json()), 4)
        uid = self.client.post("/api/sessions").json()["id"]
        self.assertEqual(self.client.get("/api/sessions/" + uid).json(), [])

    def test_auto(self):
        self.model.ainvoke.side_effect = [AIMessage(content="摘要"), AIMessage(content="结果")]
        with patch("my_agent.context.manager.window", return_value=10000), patch(
                "my_agent.context.manager.estimate", side_effect=[9000, 2000]):
            self.assertTrue(self.send("继续任务").json()["compressed"])
        self.assertEqual(len(store.segments(store.ROOT / self.uid)), 2)
        self.assertIn("继续任务", self.model.ainvoke.call_args.args[0][1].content)

    def test_manual_compression_keeps_segment_if_summary_cannot_fit(self):
        self.model.ainvoke.side_effect = [AIMessage(content="答复"), AIMessage(content="有效摘要")]
        self.assertEqual(self.send("问题").status_code, 200)
        folder = store.ROOT / self.uid
        original, = store.segments(folder)
        before = original.read_bytes()
        with patch("my_agent.context.manager.window", return_value=1024), patch(
            "my_agent.context.manager.read_memory", return_value={"content": " x" * 1500}
        ):
            response = self.client.post(self.url + "/compact")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(store.segments(folder), [original])
        self.assertEqual(original.read_bytes(), before)
