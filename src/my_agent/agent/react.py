from abc import abstractmethod
from .base import BaseAgent

class ReActAgent(BaseAgent):
    """思考、行动，再将观察结果交给下一步。"""
    async def step(self) -> str | None:
        answer = await self.think()
        if not answer.tool_calls:
            return self.finish(answer)
        self.record(answer)
        await self.act(answer)
        return None

    def finish(self, answer):
        self.record(answer)
        return answer.text

    @abstractmethod
    async def think(self):
        pass

    @abstractmethod
    async def act(self, answer):
        pass
