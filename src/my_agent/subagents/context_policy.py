"""委派时选择背景。分支仅创建一次，后续恢复走子会话自己的 Journal。"""
from typing import Literal
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from ..context.compression import estimate

Mode = Literal["isolated", "selective", "fork"]


def build_seed(parent, mode: Mode, summary: str, user_turns: list[int]):
    """读取 prepare 的输出，而不是已经追加了 task 调用的 parent.messages。"""
    if mode != "selective" and (summary or user_turns):
        raise ValueError("context_summary 和 user_turns 仅限 selective 模式")
    if mode == "isolated":
        return []
    snapshot = parent.decision_input
    if mode == "selective":
        users = [m for m in snapshot if isinstance(m, HumanMessage) and m.name not in ("background_result", "team_message")
                 and not m.text.startswith("历史摘要（仅供参考）：")]
        if any(n < 1 or n > len(users) for n in user_turns):
            raise ValueError("user_turns 超出当前可见的用户消息范围，请改用 context_summary")
        parts = [summary] if summary else []
        for n in sorted(set(user_turns), reverse=True):
            parts.append("用户原话：" + users[-n].text)
        if not parts:
            raise ValueError("selective 需要 context_summary 或 user_turns")
        return [HumanMessage(content="主智能体选定的背景（仅供参考）：\n" + "\n".join(parts))]

    if mode != "fork" or not snapshot:
        raise ValueError("fork 需要当前主模型的决策快照")
    # 主控指令只适用于 Manus。长期记忆和计划只作为当时的只读背景。
    background = snapshot[0].text.removeprefix(parent.prompt)
    seed = [HumanMessage(content="以下是主会话快照，仅作参考。" + background)]
    for msg in snapshot[1:]:
        # 复制消息语义和工具配对，不带父模型元数据或私有字段。
        if isinstance(msg, AIMessage):
            seed.append(AIMessage(content=msg.content, tool_calls=msg.tool_calls))
        elif isinstance(msg, ToolMessage):
            seed.append(ToolMessage(content=msg.content, tool_call_id=msg.tool_call_id,
                                    name=msg.name, status=msg.status))
        elif isinstance(msg, HumanMessage):
            seed.append(HumanMessage(content=msg.content, name=msg.name))
    return seed


def check_budget(context, seed, prompt):
    """不静默截断继承内容。超限时让主模型改用更精简的委派。"""
    if not seed:
        return 0
    messages = [SystemMessage(content=context.prompt), *seed, HumanMessage(content=prompt)]
    if not context.fits(messages):
        raise ValueError("继承后超过子智能体输入预算，请缩短背景或改用 selective / isolated")
    return estimate(seed, []) - estimate([], [])
