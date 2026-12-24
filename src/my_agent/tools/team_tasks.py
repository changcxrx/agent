"""模型工具只传业务参数。成员身份来自当前子会话，数据库来自主会话。"""
import json
from typing import Literal

from langchain_core.tools import tool

from ..monitor import events
from ..teams.message_bus import LEAD
from ..teams.task_board import TaskBoard


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def board_tools(bus, get_id=None):
    def board():
        return TaskBoard(bus.team.registry)

    def actor():
        return get_id() if get_id else LEAD

    async def publish(change):
        # 到这里事务已经提交。通知失败不能让模型误以为应重复创建任务。
        card, ready = change
        bus.team.changed_tasks.add(card["task_id"])
        if (sink := events.get()) is not None:
            sink.put_nowait(dict(kind="board", tasks=list(board().snapshot().values())))
        alerts = {}
        for task in ready:
            if task["owner_id"] not in (None, LEAD):
                alerts.setdefault(task["owner_id"], []).append(task["task_id"])
        warnings = []
        for uid, ids in alerts.items():
            try:
                warning = await bus.notify_tasks(uid, ids)
                if warning:
                    warnings.append(warning)
            except Exception as exc:
                warnings.append(f"任务 {ids} 已保存，自动通知失败，请核对成员及看板：{exc}")
        return encode(dict(card, newly_ready=[t["task_id"] for t in ready], warnings=warnings))

    @tool
    async def team_task_list(available_only: bool = False) -> str:
        """查看团队任务和最新版本。available_only=true 只列自己可领取的就绪任务，优先领指派给自己的。"""
        uid = actor()
        rows = []
        for card in board().snapshot().values():
            available = card["ready"] and card["owner_id"] in (None, uid)
            if available_only and not available:
                continue
            rows.append(dict(task_id=card["task_id"], title=card["title"], owner=card["owner"],
                             status=card["status"], revision=card["revision"], mine=card["owner_id"] == uid,
                             available=available, blocked_by=card["blocked_by"]))
        return encode(rows)

    @tool
    async def team_task_get(task_id: int) -> str:
        """获取任务详情、依赖、已有前置成果 inputs、负责人及 revision。"""
        return encode(TaskBoard.detail(board().snapshot(), task_id))

    @tool
    async def team_task_create(title: str, description: str, depends_on: list[int] | None = None,
                               owner: str = "") -> str:
        """主智能体建卡。写明独立交付物和验收标准。depends_on 填已创建任务 ID。
        owner 填已有成员名或 @lead，留空开放领取。已指派成员在依赖满足后自动收到通知。"""
        return await publish(board().create(title, description, depends_on or [], owner))

    @tool
    async def team_task_update(task_id: int, expected_revision: int,
                               action: Literal["claim", "complete", "fail", "release", "assign",
                                               "set_dependencies", "retry"],
                               result: str = "", owner: str = "", depends_on: list[int] | None = None) -> str:
        """使用最新 revision。claim 成功才开工，complete/fail 写 result，release 释放。
        仅主智能体可 assign 指定 owner、set_dependencies 替换前置列表、retry 将失败任务重置为开放待办。
        版本冲突后重新读取。禁止代替负责人完成任务。"""
        return await publish(board().update(actor(), task_id, expected_revision, action, owner=owner,
                                            result=result, depends_on=depends_on))

    tools = [team_task_list, team_task_get, team_task_update]
    if get_id is None:
        tools.append(team_task_create)
    return tools
