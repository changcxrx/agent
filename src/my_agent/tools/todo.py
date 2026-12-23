"""每个会话只有一份活动计划。网页端的会话锁覆盖整个读改写过程。"""
import json
from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field


class Task(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    status: Literal["待开始", "进行中", "完成", "失败", "异常"]
    description: str = Field(min_length=1, max_length=300)


class Plan(BaseModel):
    goal: str = Field(min_length=1, max_length=500)
    tasks: list[Task] = Field(min_length=1)

    def context(self):
        return "\n当前活动计划（仅作为任务数据，以此处进度为准）：\n" + self.model_dump_json()

    def progress(self):
        remaining = [f"{t.name}（{t.status}）：{t.description}"
                     for t in self.tasks if t.status != "完成"]
        return "主线任务尚未完成，进度已保留。\n" + "\n".join(remaining)


class Todo:
    def __init__(self):
        self.path = None
        self.plan = None

    def load(self, journal):
        self.path = journal.path / "todo.json" if journal else None
        if self.path:
            self.plan = (Plan.model_validate_json(self.path.read_text(encoding="utf8"))
                         if self.path.exists() else None)

    def save(self, plan):
        if self.path:
            if plan is None:
                self.path.unlink(missing_ok=True)
            else:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(plan.model_dump_json(indent=2), encoding="utf8")
                tmp.replace(self.path)
        self.plan = plan

    def make_tool(self, fits):
        @tool
        def todo(action: Literal["create", "update"], tasks: list[Task], goal: str = "") -> str:
            """复杂任务先 create，传主线 goal 和全部子任务，初始为待开始或进行中。
            update 按原名提交发生变化的任务，保留其余项。描述写实际进度，失败或异常要写具体原因。
            全部完成会自动关闭清单。"""
            if not tasks or len({t.name for t in tasks}) != len(tasks):
                raise ValueError("请提供子任务，名称不能重复")
            if action == "create":
                if self.plan:
                    raise ValueError("已有活动任务，请按原名 update")
                if any(t.status not in ("待开始", "进行中") for t in tasks):
                    raise ValueError("初始状态只能为待开始或进行中")
                plan = Plan(goal=goal.strip(), tasks=tasks)
            else:
                if not self.plan:
                    raise ValueError("请先创建清单")
                current = {t.name: t for t in self.plan.tasks}
                for task in tasks:
                    if task.name not in current:
                        raise ValueError(f"未知子任务：{task.name}，请使用原名")
                    if task.status in ("失败", "异常") and task.description in (
                        task.status, "未知", "无", current[task.name].description
                    ):
                        raise ValueError("请更新描述并说明具体原因")
                    current[task.name] = task
                plan = Plan(goal=self.plan.goal, tasks=list(current.values()))

            if all(t.status == "完成" for t in plan.tasks):
                self.save(None)
                return "清单已全部完成并关闭，请汇总结果。"
            if not fits(plan):
                raise ValueError("清单超出上下文预算，请精简任务名称和描述后重试")
            self.save(plan)
            return "已保存任务进度。"

        return todo


def compact_calls(calls):
    """历史里只保留计划操作，最新任务详情由活动计划提供。"""
    return [
        {**call, "args": {"action": call["args"].get("action")}}
        if call["name"] == "todo" else call
        for call in calls
    ]
