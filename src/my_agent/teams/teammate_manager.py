"""空闲成员按需激活，无常驻轮询。当前主会话就是成员作用域。"""
import asyncio
import re
from contextlib import contextmanager
from uuid import uuid4

from ..memory.short_term import store
from ..monitor import events
from ..subagents.registry import AgentRegistry, DB_NAME

MEMBER_LIMIT = 5
WAKEABLE = ("idle", "interrupted", "failed")


def recover_members():
    for file in store.ROOT.glob("*/" + DB_NAME):
        if file.is_symlink() or file.parent.is_symlink():
            continue
        try:
            with store.session(file.parent.name):
                AgentRegistry(file.parent).recover()
        except store.SessionError:
            continue  # 另一进程仍持有这个会话


class TeammateManager:
    def __init__(self, context):
        self.context = context
        self.changed_tasks = set()

    @property
    def registry(self):
        return AgentRegistry(store.ROOT / self.context.session_id())

    def notify(self):
        sink = events.get()
        if sink is not None:
            sink.put_nowait(dict(kind="members", members=self.registry.members()))

    def identity(self, name, role):
        name = name.strip() or "agent-" + uuid4().hex[:8]
        role = role.strip() or "通用助手"
        if not re.fullmatch(r"[\w-]{1,32}", name):
            raise ValueError("成员名限 1 到 32 个中英文字母、数字、下划线或短横线")
        if len(role) > 80 or not role.isprintable():
            raise ValueError("角色请使用不超过 80 字的单行描述")
        return dict(name=name, role=role)

    def register(self, identity, mode, allocate):
        return self.registry.create(identity["name"], identity["role"], mode, MEMBER_LIMIT, allocate)

    def resolve(self, key):
        member = self.registry.find(key.strip())
        if not member:
            raise ValueError("当前会话没有这个成员，请调用 list_agents")
        return member

    def shutdown(self, key):
        member = self.resolve(key)
        uid = member["agent_id"]
        self.registry.transition(uid, WAKEABLE, "stopped")
        self.notify()
        return self.registry.find(uid)

    @contextmanager
    def execution(self, uid, job_id, child):
        """只有运行中的作业能结束自己。异常和取消也必须释放身份。"""
        registry = self.registry
        registry.transition(uid, WAKEABLE, "queued", job_id)
        end = "failed"
        try:
            self.notify()
            yield
            end = "failed" if child.limit_reached else "idle"
        except asyncio.CancelledError:
            end = "interrupted"
            raise
        finally:
            registry.transition(uid, ("queued", "running"), end, job_id)
            self.notify()

    def running(self, uid, job_id):
        self.registry.transition(uid, ("queued",), "running", job_id)
        self.notify()
