from ..monitor import current
from abc import ABC, abstractmethod
from langchain_core.messages import AIMessage

from ..context.manager import ContextManager


class BaseAgent(ABC):
    """管理任务消息及执行循环。"""
    def __init__(self, system_prompt: str, max_steps: int = 5, context=None):
        if max_steps < 1:
            raise ValueError("max_steps 必须大于 0")
        self.limit_reached = False
        self.round_number = 0
        self.max_steps = max_steps
        self.plan_limit = max_steps
        self.step_limit = max_steps
        self.context = context or ContextManager(system_prompt)

    @property
    def messages(self):
        return self.context.messages

    @property
    def journal(self):
        return self.context.journal

    @journal.setter
    def journal(self, journal):
        self.context.journal = journal

    def record(self, msg):
        self.context.record(msg)

    async def run(self, request: str, history: list[dict] | None = None) -> str:
        self.limit_reached = False
        self.context.start(request, history)
        self.step_limit = self.max_steps
        if self.context.todo and self.context.todo.plan:
            self.step_limit = self.plan_limit
        self.round_number = 0
        while self.round_number < self.step_limit:
            self.round_number += 1
            if progress := current.get():
                progress.update("思考中", step=self.round_number, limit=self.step_limit)
            result = await self.step()
            if result is not None:
                return result
        if progress := current.get():
            progress.data["limited"] = True
        self.limit_reached = True
        result = self.limit_message()
        self.record(AIMessage(content=result))
        return result

    def limit_message(self):
        return f"达到最大步数（{self.step_limit}），任务未完成。"

    @abstractmethod
    async def step(self) -> str | None:
        """返回最终答案；None 表示继续。"""
