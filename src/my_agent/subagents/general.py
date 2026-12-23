"""通用子智能体只接收委派说明和自己的历史记录。"""
from ..agent.tool_call import ToolCallAgent
from ..context.manager import ContextManager
from ..tools.offline import add, current_time, text_statistics
from ..tools.online import current_weather, search_location, search_wikipedia


PROMPT = """你是独立执行子任务的助手。只处理委派的任务，必要时调用工具并核实结果。
你只能看到本次委派及自己的历史。背景不足时说明缺少的信息，不猜测主会话内容。
用简洁中文返回结论、关键依据和未解决的问题。工具失败要如实说明。"""


class GeneralSubAgent(ToolCallAgent):
    def __init__(self, model, journal, mcp_tools=()):
        context = ContextManager(PROMPT, include_memory=False)
        context.journal = journal
        tools = [add, current_time, text_statistics, search_location,
                 current_weather, search_wikipedia, *mcp_tools]
        super().__init__(model, tools, PROMPT, max_steps=12, context=context)
