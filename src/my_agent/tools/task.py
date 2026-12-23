"""把一次可恢复的子任务封装成主智能体的本地工具。"""
import json
from ..monitor import track
from uuid import UUID

from langchain_core.tools import tool

from ..memory.short_term import store
from ..subagents.general import GeneralSubAgent


TASK_CONCURRENCY = 3


def task_batches(calls):
    """连续委派可以并发。查询、普通工具和重复恢复同一会话时先等上一批。"""
    batch = []
    active_ids = set()
    for call in calls:
        args = call["args"]
        delegate = call["name"] == "task" and str(args.get("prompt", "")).strip()
        uid = args.get("agent_id")
        if uid is not None:
            try:
                uid = UUID(str(uid))
            except ValueError:
                delegate = False
        if batch and (not delegate or uid in active_ids):
            yield batch
            batch = []
            active_ids.clear()
        if not delegate:
            yield [call]
            continue
        batch.append(call)
        if uid is not None:
            active_ids.add(uid)
    if batch:
        yield batch


def make_task(parent, mcp_tools, slots):
    @tool
    async def task(prompt: str = "", agent_id: str | None = None) -> str:
        """委派可独立完成、需要大量中间信息或多轮工具的子任务。
        独立任务请在同一轮连续调用多次 task，依赖任务分轮调用。
        新建时仅传 prompt，写清背景、目标、约束和交付要求。子智能体看不到主会话。
        追问时传原 agent_id 和新 prompt。无参数时列出本会话已有子智能体。
        返回 agent_id 和 result。"""
        root = store.ROOT / parent.session_id() / "subagents"
        prompt = prompt.strip()
        if not prompt:
            if agent_id is not None:
                raise ValueError("继续执行需要提供 prompt")
            return json.dumps(store.listing(root=root), ensure_ascii=False)

        with track(prompt, agent_id) as progress:
            async with slots:
                if agent_id is None:
                    uid = store.create(root=root)
                else:
                    uid = str(UUID(agent_id))
                    if not (root / uid).is_dir() or (root / uid).is_symlink():
                        raise ValueError("当前会话中找不到该子智能体，请调用无参数 task 查询")

                if progress:
                    progress.update("启动中", agent_id=uid)
                with store.session(uid, root=root) as journal:
                    child = GeneralSubAgent(parent.raw_model, journal, mcp_tools)
                    try:
                        result = await child.run(prompt)
                    except Exception as exc:
                        raise RuntimeError(f"子任务中断，可用 agent_id={uid} 恢复（{type(exc).__name__}）") from exc
                    return json.dumps({"agent_id": uid, "result": result}, ensure_ascii=False)

    return task
