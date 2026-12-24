from ..monitor import current, events
from langchain_core.messages import AIMessage, ToolMessage

from ..tools.results import make_reader
from .react import ReActAgent

class ToolCallAgent(ReActAgent):
    """统一异步执行本地工具与 MCP 工具。"""
    def __init__(self, model, tools, system_prompt: str, max_steps: int = 5, context=None):
        super().__init__(system_prompt, max_steps, context)
        tools = [*tools, make_reader(self.context.session_id)]
        self.tools = {tool.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("工具名称重复，请检查本地工具和 MCP 工具")
        self.context.bind(model, tools)

    async def think(self):
        messages = await self.context.prepare()
        answer = await self.call_model(messages)
        if progress := current.get():
            progress.usage(answer, messages, self.context.schemas)
        return answer

    async def call_model(self, messages):
        """网页主智能体逐 token 流式，CLI 与子智能体保持一次性调用。"""
        progress = current.get()
        if events.get() is None or (progress and progress.data.get("agent_id")):
            return await self.context.model.ainvoke(messages)
        sink = events.get()
        chunks = None
        async for chunk in self.context.model.astream(messages):
            if chunk.text:
                run = progress.data["run"] if progress else None
                sink.put_nowait(dict(kind="token", run=run, text=chunk.text))
            chunks = chunk if chunks is None else chunks + chunk
        if chunks is None:
            return AIMessage(content="")
        data = chunks.model_dump(exclude={"type", "chunks"})
        return AIMessage(**data)

    async def invoke_tool(self, call):
        progress = current.get()
        if not progress:
            return await self._invoke_tool(call)
        # 并发批次各自保留位置，不能用 tools[-1] 标记先完成的任务。
        tools = progress.data["tools"]
        index = len(tools)
        tools.append(dict(name=call["name"], step=progress.data["step"], status="调用中"))
        progress.update("调用工具")
        result = await self._invoke_tool(call)
        tools[index] = {**tools[index], "status": "失败" if result.status == "error" else "成功"}
        progress.update("处理结果")
        return result

    async def _invoke_tool(self, call):
        """执行一次调用，交给外层按请求顺序记录结果。"""
        tool = self.tools.get(call["name"])
        try:
            if tool is None:
                raise ValueError(f"未知工具：{call['name']}")
            result = await tool.ainvoke(call["args"])
            if isinstance(result, ToolMessage):
                return result.model_copy(update={"tool_call_id": call["id"]})
            return ToolMessage(content=str(result), tool_call_id=call["id"])
        except Exception as exc:
            return ToolMessage(content=f"工具执行失败：{exc}", tool_call_id=call["id"], status="error")

    async def act(self, answer):
        for call in answer.tool_calls:
            self.record(await self.invoke_tool(call))
