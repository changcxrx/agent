import unittest
from unittest.mock import patch, AsyncMock
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from my_agent.agent.manus import Manus
from my_agent.mcp.client import load_mcp_tools
from my_agent.tools.offline import add, current_time, text_statistics
from my_agent.tools.online import search_location, current_weather, search_wikipedia

class FakeModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.seen = []
    def bind_tools(self, tools):
        return self
    async def ainvoke(self, messages):
        self.seen.append(list(messages))
        return next(self.responses)

class AgentTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_loop_and_mcp(self):
        @tool
        async def remote_example(value: str) -> str:
            """模拟 MCP 工具。"""
            return "remote:" + value
        model = FakeModel([
            AIMessage(content="", tool_calls=[{"name":"add","args":{"a":2,"b":3},"id":"1"}, {"name":"remote_example","args":{"value":"hi"},"id":"2"}]),
            AIMessage(content="完成"),
        ])
        self.assertEqual(await Manus(model, [remote_example]).run("任务"), "完成")
        self.assertEqual([m.content for m in model.seen[1] if isinstance(m, ToolMessage)], ["5.0", "remote:hi"])

    async def test_limit_and_reset(self):
        call = AIMessage(content="", tool_calls=[{"name":"missing","args":{},"id":"1"}])
        model = FakeModel([call, AIMessage(content="新的答案")])
        agent = Manus(model, max_steps=1)
        self.assertIn("未完成", await agent.run("第一个"))
        self.assertEqual(await agent.run("第二个"), "新的答案")
        self.assertEqual(len(model.seen[1]), 2)

    async def test_tools(self):
        self.assertEqual(add.invoke({"a": 2, "b": 3}), 5)
        self.assertIn("+08:00", current_time.invoke({"timezone": "Asia/Shanghai"}))
        self.assertIn("字符数: 3", text_statistics.invoke({"text": "abc"}))
        with patch("my_agent.tools.online._get", new_callable=AsyncMock, return_value={"results": [{"name":"Paris"}], "current": {"temperature_2m": 10}, "query": {"search": [{"title":"Python"}]}}):
            self.assertIn("Paris", await search_location.ainvoke({"name": "Paris"}))
            self.assertIn("10", await current_weather.ainvoke({"latitude": 48.8, "longitude": 2.3}))
            self.assertIn("Python", await search_wikipedia.ainvoke({"query": "Python"}))

    async def test_mcp_disabled_and_enabled(self):
        with patch.dict("os.environ", {"MCP_ENABLED":"false"}):
            self.assertEqual(await load_mcp_tools(), [])
        with patch.dict("os.environ", {"MCP_ENABLED":"true", "MCP_URL":"https://example.com/mcp"}):
            with patch("my_agent.mcp.client.MultiServerMCPClient") as client:
                client.return_value.get_tools = AsyncMock(return_value=["tool"])
                self.assertEqual(await load_mcp_tools(), ["tool"])
                self.assertEqual(client.call_args.args[0]["deepwiki"]["url"], "https://example.com/mcp")

if __name__ == "__main__":
    unittest.main()
