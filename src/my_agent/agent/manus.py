import asyncio

from .tool_call import ToolCallAgent
from ..context.manager import ContextManager
from ..memory.long_term.tools import remember
from ..tools.offline import add, current_time, text_statistics
from ..tools.online import search_location, current_weather, search_wikipedia
from ..tools.todo import Todo
from ..tools.task import make_task, task_batches, TASK_CONCURRENCY


RULES = """你是一个有帮助的助手。请用中文回答。
用户明确要求记住的内容或反复提到的稳定偏好，用 remember 工具保存，避免重复。
需要实时数据或计算时选择合适的工具，失败时如实说明，不要编造结果。
需要独立调研或分析大量中间结果时，可调用 task 委派。交代必要背景和交付标准。
多个子任务相互独立时，在同一条模型回复中连续发出多个 task 调用，等待整批结果后核对并汇总。
有依赖时分轮委派，拿到前置结果再安排后续任务。不要并发执行会修改同一资源的任务。
追问同一子任务时用原 agent_id 恢复；忘记编号可无参数调用 task 查询。根据返回结果验证任务进度。
复杂、多阶段或预计需要多轮工具的任务，先用 todo 创建主线目标和完整子任务清单。简单问题直接处理。
有活动计划时，每轮先逐项核对状态、描述和上轮工具结果，用 todo 更新发生变化的项。
执行前标为进行中，得到结果并验证后才能标为完成。失败或异常要写明原因和下一步。
不要把尚未执行的工具与依赖其结果的完成标记一起提交。可恢复时继续执行。
受阻需要用户补充时说明原因并提出具体问题。仅在清单全部完成后汇总最终答案。"""


class Manus(ToolCallAgent):
    """组装提示词、本地工具与可选 MCP 工具。"""
    def __init__(self, model, mcp_tools=None, max_steps=None, *, task_slots=None):
        self.todo = Todo()
        context = ContextManager(RULES, self.todo)
        tools = [add, current_time, text_statistics, remember, search_location,
                 current_weather, search_wikipedia, self.todo.make_tool(context.plan_fits)]
        mcp_tools = tuple(mcp_tools or ())
        if task_slots is None:
            task_slots = asyncio.Semaphore(TASK_CONCURRENCY)
        tools.append(make_task(context, mcp_tools, task_slots))
        tools.extend(mcp_tools)
        super().__init__(model, tools, RULES, 5 if max_steps is None else max_steps, context)
        self.plan_limit = 30 if max_steps is None else max_steps

    async def act(self, answer):
        for batch in task_batches(answer.tool_calls):
            if len(batch) == 1:
                self.record(await self.invoke_tool(batch[0]))
                continue
            # gather 按调用顺序返回，只有主循环向父会话写入结果。
            results = await asyncio.gather(*(self.invoke_tool(call) for call in batch))
            for result in results:
                self.record(result)
        self.context.review = False
        if self.todo.plan:
            self.step_limit = self.plan_limit

    def finish(self, answer):
        plan = self.todo.plan
        if not plan:
            return super().finish(answer)
        blocked = any(t.status in ("失败", "异常") for t in plan.tasks)
        if not blocked and not self.context.review:
            self.context.review = True
            return None
        progress = plan.progress()
        if blocked:
            progress += "\n" + answer.text
        return super().finish(answer.model_copy(update={"content": progress}))

    def limit_message(self):
        text = super().limit_message()
        if self.todo.plan:
            text += "\n" + self.todo.plan.progress()
        return text
