"""仅记录计数和执行标识，不记录提示词、参数或工具正文。"""
import json
from collections import Counter
from ..monitor import current, events
from .tokens import count


def tokens(value):
    return count(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))


def publish(messages, total, window, *, schemas=(), system=None, request=None,
            report=None, mode="decision", external=0):
    sink = events.get()
    if sink is None:
        return
    parts = Counter()
    if schemas:
        parts["工具定义"] = tokens(schemas)
    if system:
        for key, value in system.items():
            parts[key] += tokens(value)
    else:
        parts["摘要指令"] = tokens(messages[0].content)
    for msg in messages[1:]:
        text = msg.content
        if mode == "summary":
            key = "待摘要记录及前序摘要"
        elif msg.type == "tool":
            key = "工具结果"
        elif msg.type == "ai":
            key = "历史模型回答"
            if msg.tool_calls:
                parts["工具调用"] += tokens(msg.tool_calls)
        elif msg.name == "team_message":
            key = "团队来信"
        elif msg.name == "background_result":
            key = "后台任务结果"
        elif msg is request:
            key = "当前任务"
        elif isinstance(text, str) and text.startswith("历史摘要（仅供参考）："):
            key = "历史摘要"
            if isinstance(request, str) and request and text.endswith(request):
                parts["当前任务"] += tokens(request)
                text = text[:-len(request)]
        else:
            key = "历史用户消息"
        parts[key] += tokens(text)
    # JSON 转义、消息结构和分词边界差额归入协议开销。
    if sum(parts.values()) > total:
        scale = total / sum(parts.values())
        parts = Counter({k:int(v*scale) for k,v in parts.items()})
    parts["消息格式及开销"] = total - sum(parts.values())
    child = current.get()
    data = child.data if child else {}
    sink.put_nowait(dict(kind="context", mode=mode, agent_id=data.get("agent_id"),
                         run=data.get("run"), step=data.get("step"), total=total,
                         window=window, parts=dict(parts), report=dict(report or {}),
                         external=external))
