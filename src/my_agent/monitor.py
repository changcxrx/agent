"""每个流式请求独享事件队列，每次委派独享一个进度对象。"""
import asyncio
import json
from uuid import UUID
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from uuid import uuid4

events = ContextVar("events", default=None)
current = ContextVar("current", default=None)


class Archive:
    """按主会话轮次追加事件。历史页面只需要每次委派的最后一份快照。"""
    def __init__(self, journal, queue, turn=None):
        journal.turn_id = turn or str(uuid4())
        self.path = journal.path / "monitor" / (journal.turn_id + ".jsonl")
        self.queue = queue

    def put_nowait(self, event):
        if self.queue is not None:
            self.queue.put_nowait(event)
        if event.get("kind") in ("token", "members", "mail", "board"):
            # 成员现状由 SQLite 维护，逐 token 事件只用于流式显示。
            return
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        with self.path.open("a", encoding="utf8") as out:
            out.write(json.dumps(event, ensure_ascii=False) + "\n")


def history(folder, turn_id, contexts=None):
    path = folder / "monitor" / (str(UUID(turn_id)) + ".jsonl")
    if not path.is_file():
        return []
    latest = {}
    with path.open("rb") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                # 进程被强制停止时最后一行可能尚未写完。
                continue
            if event.get("kind") == "context":
                if contexts is not None:
                    contexts.append(event)
                continue
            latest[event["run"]] = event
    for event in latest.values():
        if not event.get("done"):
            event.update(done=True, state="执行中断")
            for tool in event["tools"]:
                if tool["status"] == "调用中":
                    tool["status"] = "中断"
    return list(latest.values())


class Progress:
    def __init__(self, prompt, uid, **fields):
        self.data = dict(run=str(uuid4()), prompt=prompt, agent_id=uid, step=0,
                         inputs=0, outputs=0, estimated=False, tools=[], **fields)
        self.update("排队中")

    def update(self, state, **fields):
        self.data.update(fields, state=state, at=monotonic())
        self.data.setdefault("queued", self.data["at"])
        if state == "启动中":
            self.data["started"] = self.data["at"]
        events.get().put_nowait({**self.data, "tools": self.data["tools"].copy()})

    def usage(self, answer, messages, schemas):
        usage = getattr(answer, "usage_metadata", None) or {}
        raw = (getattr(answer, "response_metadata", None) or {}).get("token_usage") or {}
        inp = usage.get("input_tokens", raw.get("prompt_tokens"))
        out = usage.get("output_tokens", raw.get("completion_tokens"))
        if inp is None or out is None:
            from .context.compression import estimate
            self.data["estimated"] = True
            if inp is None:
                inp = estimate(messages, schemas)
            if out is None:
                out = estimate([answer], [])
        self.data["inputs"] += inp
        self.data["outputs"] += out
        self.update("处理响应")


@contextmanager
def track(prompt, uid, **fields):
    if events.get() is None:
        yield None
        return
    progress = Progress(prompt, uid, **fields)
    token = current.set(progress)
    try:
        yield progress
    except asyncio.CancelledError:
        progress.update("已取消", done=True)
        raise
    except Exception as exc:
        progress.update("失败", done=True, error=type(exc.__cause__ or exc).__name__)
        raise
    else:
        state = "达到步数上限" if progress.data.get("limited") else "完成"
        progress.update("已暂停" if progress.data.get("paused") else state, done=True)
    finally:
        current.reset(token)
