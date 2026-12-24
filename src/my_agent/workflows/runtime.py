"""持久化主智能体的调度位置。对话、看板、成员仍使用各自原有的存储。"""
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from langchain_core.messages import AIMessage, messages_from_dict, messages_to_dict
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..memory.short_term.store import SessionError, rows
from ..monitor import current
from .job_log import JobLog

DB = "checkpoints.sqlite3"


class State(TypedDict, total=False):
    turn: str
    request: str
    step: int
    limit: int
    review: bool
    join: bool
    mail_count: int
    changed: list[int]
    decision: dict
    seed: list
    pause: bool
    reply: str | None
    status: str


def config(folder):
    return {"configurable": {"thread_id": folder.name}, "recursion_limit": 512}


def describe(snapshot):
    data = snapshot.values
    active = bool(snapshot.next)
    waiting = any(t.interrupts for t in snapshot.tasks)
    return dict(status=("paused" if waiting else "interrupted") if active else data.get("status", "empty"),
                checkpoint_id=snapshot.config["configurable"].get("checkpoint_id") if snapshot.config else None,
                turn_id=data.get("turn"), step=data.get("step", 0), limit=data.get("limit", 0),
                next=list(snapshot.next), tools=[c["name"] for c in data.get("decision", {}).get("tool_calls", [])],
                resumable=active)


async def status(folder: Path):
    if not (folder / DB).exists():
        return dict(status="empty", resumable=False)
    async with AsyncSqliteSaver.from_conn_string(str(folder / DB)) as saver:
        return describe(await Workflow(None).compile(saver).aget_state(config(folder)))


class Workflow:
    def __init__(self, agent):
        self.agent = agent
        self.restored = False
        self.recovered_results = False

    def compile(self, saver):
        g = StateGraph(State)
        for name in ("begin", "think", "gate", "act", "respond", "limit_hit", "closed"):
            g.add_node(name, getattr(self, name))
        g.add_edge(START, "begin")
        g.add_edge("begin", "think")
        g.add_conditional_edges("think", lambda s: (
            "respond" if not s["decision"]["tool_calls"] else "gate" if s["pause"] else "act"))
        g.add_edge("gate", "act")
        g.add_conditional_edges("act", self.route)
        g.add_conditional_edges("respond", self.route)
        g.add_edge("limit_hit", "closed")
        g.add_edge("closed", END)
        return g.compile(checkpointer=saver)

    @staticmethod
    def route(state):
        if state["reply"] is not None:
            return "closed"
        return "think" if state["step"] < state["limit"] else "limit_hit"

    def saved(self):
        a = self.agent
        return dict(step=a.round_number, limit=a.step_limit, review=a.context.review,
                    join=a.join_before_think, mail_count=a.bus.count, changed=sorted(a.teammates.changed_tasks))

    def progress(self, node):
        a = self.agent
        if progress := current.get():
            progress.update(progress.data["state"], workflow_node=node,
                            step=a.round_number, limit=a.step_limit)

    async def begin(self, state):
        a = self.agent
        if self.restored and any(r.get("turn_id") == state["turn"] for r in rows(a.journal.file)):
            a.context.restore(state["request"])
        else:
            a.context.start(state["request"])
        a.step_limit = a.plan_limit if a.todo.plan else a.max_steps
        return self.saved()

    async def think(self, state):
        a = self.agent
        a.round_number = state["step"] + 1
        self.progress("think")
        if progress := current.get():
            progress.update("思考中", step=a.round_number, limit=a.step_limit)
        answer = await a.think()
        # 仅在需要继承上下文的委派被挂起时，保留那次决策输入的快照。
        fork = any(c["name"] in ("task", "spawn_agent") and c["args"].get("context_mode")
                   in ("fork", "selective") for c in answer.tool_calls)
        self.recovered_results = False
        return dict(**self.saved(), decision=dict(content=answer.content, tool_calls=answer.tool_calls),
                    seed=messages_to_dict(list(a.context.decision_input)) if fork else [])

    async def gate(self, state):
        # 动态中断会从本节点开头重入。中断前只构造提示，不写日志、不执行工具。
        interrupt({"tools": [c["name"] for c in state["decision"]["tool_calls"]]})
        return {"pause": False}

    def key(self, state, suffix):
        return f"{state['turn']}:{state['step']}:{suffix}"

    def previous(self, key):
        if self.restored:
            return next((m for m in rows(self.agent.journal.file) if m.get("flow_key") == key), None)
        return None

    def uncertain(self, key, previous):
        # 工具调用编号可能跨轮复用，仅核对该批次之后的原始结果。
        pending = {c["id"] for c in previous["tool_calls"]}
        started = False
        for item in rows(self.agent.journal.file):
            if item.get("flow_key") == key:
                started = True
            elif started and item["role"] == "tool":
                if item.get("status") == "error" and item["content"] == "上次执行中断，结果未知":
                    return True
                pending.discard(item["tool_call_id"])
        return bool(pending)

    async def act(self, state):
        a = self.agent
        self.progress("act")
        key = self.key(state, "act")
        previous = self.previous(key)
        if previous:
            # 模型的工具请求已落盘，不能假设上次尚未执行。Journal.load 已补齐未知结果。
            if self.uncertain(key, previous):
                return self.stop(state, "上次工具批次中断，部分结果未知。为避免重复操作，已停止本轮，请核对后再继续。")
            a.after_tools(AIMessage(**state["decision"]))
        else:
            answer = AIMessage(**state["decision"])
            if state["seed"]:
                a.context.decision_input = tuple(messages_from_dict(state["seed"]))
            a.journal.flow_key = key
            try:
                a.record(answer)
            finally:
                a.journal.flow_key = None
            await a.act(answer)
        return dict(**self.saved(), decision={}, seed=[])

    async def respond(self, state):
        a = self.agent
        self.progress("respond")
        key = self.key(state, "reply")
        prior = self.previous(key)
        if prior:
            reply = AIMessage(content=prior["content"]).text
        elif self.recovered_results:
            reply = None  # 生成草稿以后恢复出新的后台结果，重新决策
        else:
            a.journal.flow_key = key
            try:
                reply = a.finish(AIMessage(**state["decision"]))
            finally:
                a.journal.flow_key = None
        return dict(**self.saved(), reply=reply, decision={})

    def stop(self, state, text, status="uncertain"):
        key = self.key(state, "stop")
        if not self.previous(key):
            self.agent.journal.flow_key = key
            try:
                self.agent.record(AIMessage(content=text))
            finally:
                self.agent.journal.flow_key = None
        return dict(reply=text, status=status, decision={}, seed=[])

    async def limit_hit(self, state):
        a = self.agent
        a.limit_reached = True
        if progress := current.get():
            progress.data["limited"] = True
        return self.stop(state, a.limit_message(), "limited")

    async def closed(self, state):
        return dict(status="completed" if state["status"] == "running" else state["status"],
                    decision={}, seed=[])

    def restore(self, state):
        a = self.agent
        a.context.restore(state["request"])
        a.round_number, a.step_limit = state["step"], state["limit"]
        a.context.review = state["review"]
        a.join_before_think = state["join"]
        a.bus.count = state["mail_count"]
        a.teammates.changed_tasks.update(state["changed"])
        self.recovered_results = a.background.log.recover(a)
        if progress := current.get():
            progress.update("恢复检查点", step=a.round_number, limit=a.step_limit)

    async def run(self, request, *, pause=False, resume=None):
        a = self.agent
        folder = a.journal.path
        cfg = config(folder)
        async with AsyncSqliteSaver.from_conn_string(str(folder / DB)) as saver:
            graph = self.compile(saver)
            snap = await graph.aget_state(cfg)
            info = describe(snap)
            a.limit_reached = False
            a.round_number, a.step_limit = 0, a.max_steps
            if resume:
                if not snap.next or resume != info["checkpoint_id"]:
                    raise SessionError("检查点已变化或任务已结束，请刷新页面")
                self.restored = True
                a.journal.turn_id = snap.values["turn"]
                a.background.log = JobLog(a.journal)
                if "begin" not in snap.next:
                    self.restore(snap.values)
                data = Command(resume=True) if info["status"] == "paused" else None
            else:
                if snap.next:
                    raise SessionError("本会话有未结束的流程，请先继续或结束本轮")
                if not a.journal.turn_id or a.journal.turn_id == info.get("turn_id"):
                    a.journal.turn_id = str(uuid4())
                a.background.log = JobLog(a.journal)
                data = State(turn=a.journal.turn_id, request=request, step=0, limit=a.max_steps,
                             review=False, join=False, mail_count=0, changed=[], decision={}, seed=[],
                             pause=pause, reply=None, status="running")
            await graph.ainvoke(data, cfg, durability="sync")
            latest = await graph.aget_state(cfg)
            a.workflow = describe(latest)
            return latest.values.get("reply")


async def abandon(journal, checkpoint_id):
    """用户明确结束挂起任务时，保留所有历史，不调用模型和工具。"""
    cfg = config(journal.path)
    async with AsyncSqliteSaver.from_conn_string(str(journal.path / DB)) as saver:
        graph = Workflow(None).compile(saver)
        snap = await graph.aget_state(cfg)
        if not snap.next or describe(snap)["checkpoint_id"] != checkpoint_id:
            raise SessionError("检查点已经变化，请刷新页面")
        journal.load()
        await graph.aupdate_state(cfg, dict(status="abandoned", decision={}, seed=[], reply=None),
                                  as_node="closed")
        return describe(await graph.aget_state(cfg))
