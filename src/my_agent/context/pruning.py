"""按模型决策轮次匹配工具结果，只替换副本中的 content。"""
import hashlib
import json
from dataclasses import dataclass
from langchain_core.messages import AIMessage, ToolMessage

CLEARED = "[cleared]"
# 微压缩保护表，三条规则满足任意一条即保护。
PROTECTED_TOOLS = frozenset({"task", "todo"})
KEEP_RESULTS = 3
KEEP_DECISIONS = 2


def signature(call):
    args = json.dumps(call["args"], sort_keys=True, ensure_ascii=False)
    return call["name"], hashlib.sha256(args.encode()).hexdigest()


@dataclass(frozen=True)
class Result:
    index: int
    decision: int
    key: tuple | None


def prune(messages, *, micro=False, duplicates_only=False, protected=PROTECTED_TOOLS):
    decision = 0
    calls = {}
    results = []
    for i, msg in enumerate(messages):
        if isinstance(msg, AIMessage):
            decision += 1
            calls = {call["id"]: signature(call) for call in msg.tool_calls}
            # todo 的参数在投影时已精简，使用原始参数的签名。
            calls.update(msg.response_metadata.get("_todo_signatures", {}))
        elif isinstance(msg, ToolMessage):
            results.append(Result(i, decision, calls.get(msg.tool_call_id)))

    output = list(messages)
    seen = set()
    for age, result in enumerate(reversed(results)):
        msg = messages[result.index]
        key = result.key
        if micro:
            name = key[0] if key else msg.name
            clear = (name and name not in protected and age >= KEEP_RESULTS
                     and decision - result.decision >= KEEP_DECISIONS)
        else:
            clear = (not duplicates_only and msg.status == "error") or (key is not None and key in seen)
            if key is not None:
                seen.add(key)
        if clear and msg.content != CLEARED:
            output[result.index] = msg.model_copy(update={"content": CLEARED})
    return output
