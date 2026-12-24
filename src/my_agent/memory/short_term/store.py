"""单机会话存档。每个会话同时只允许一次写操作。"""
import fcntl
import json
import os
from datetime import datetime, timedelta
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_from_dict, messages_to_dict

ROOT = Path(__file__).parent / "sessions"


class SessionError(Exception):
    pass


STAMP = "%Y%m%d%H%M%S%f"


def new_segment(path, previous=None):
    now = datetime.now()
    # 旧版 Unix 纳秒时间戳为 19 位，按整数排序时排在新文件前。
    if previous and len(previous.stem) == 20:
        last = datetime.strptime(previous.stem, STAMP)
        if now <= last:
            now = last + timedelta(microseconds=1)
    return path / (now.strftime(STAMP) + ".jsonl")


def create(*, root=None):
    root = root or ROOT
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / str(uuid4())
    path.mkdir(mode=0o700)
    new_segment(path).touch(exist_ok=False)
    return path.name


def segments(path):
    return sorted(path.glob("[0-9]*.jsonl"), key=lambda p: int(p.stem))


def rows(file):
    with file.open(encoding="utf8") as stream:
        for line in stream:
            yield json.loads(line)


def listing(*, root=None):
    result = []
    for path in (root or ROOT).glob("*"):
        if path.is_symlink():
            continue
        files = segments(path)
        if files:
            first = next(rows(files[0]), {})
            result.append(dict(id=path.name, title=first.get("content", "")[:24] or "新会话",
                               updated=files[-1].stat().st_mtime))
    return sorted(result, key=lambda x: x["updated"], reverse=True)


@contextmanager
def session(uid, *, root=None):
    path = (root or ROOT) / str(uid)  # API 只接受 UUID
    if not path.is_dir():
        raise SessionError("会话不存在")
    with (path / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SessionError("该会话正在处理请求，请稍后再试")
        yield Journal(path)


def encode(record):
    return json.dumps(record, ensure_ascii=False) + "\n"


class Journal:
    def __init__(self, path):
        self.path = path
        self.file = segments(path)[-1]
        self.rotated = False
        self.turn_id = None
        self.flow_key = None

    def transcript(self):
        for file in segments(self.path):
            for item in rows(file):
                if item["role"] in ("user", "assistant") and not item.get("tool_calls"):
                    yield item

    def seed(self, mode, prompt, messages):
        """只给空白子会话写一次起点。第一行的 content 用作子任务列表标题。"""
        if self.file.stat().st_size:
            raise SessionError("只能初始化新子会话")
        self._append(dict(role="inheritance", mode=mode, content=prompt,
                          messages=messages_to_dict(messages)))

    def load(self, recover=True):
        messages = []
        pending = set()
        for item in rows(self.file):
            item.pop("turn_id", None)
            item.pop("flow_key", None)
            role = item.pop("role")
            if role == "inheritance":
                messages.extend(messages_from_dict(item["messages"]))
            elif role == "summary":
                messages.append(HumanMessage(content="历史摘要（仅供参考）：\n" + item["content"]))
            elif role == "team_message":
                messages.append(HumanMessage(name="team_message", **item))
            elif role == "background":
                messages.append(HumanMessage(name="background_result", **item))
            elif role == "user":
                messages.append(HumanMessage(**item))
            elif role == "assistant":
                messages.append(AIMessage(**item))
                pending.update(c["id"] for c in item.get("tool_calls", []))
            else:
                pending.discard(item["tool_call_id"])
                messages.append(ToolMessage(**item))
        # 上次进程中断时不重复执行可能有副作用的工具。
        for key in pending:
            msg = ToolMessage(content="上次执行中断，结果未知", tool_call_id=key, status="error")
            if recover:
                self.append(msg)
            messages.append(msg)
        return messages

    def append(self, msg):
        item = dict(content=msg.content)
        if isinstance(msg, AIMessage):
            item.update(role="assistant", tool_calls=msg.tool_calls)
            if self.flow_key:
                item["flow_key"] = self.flow_key
        elif isinstance(msg, ToolMessage):
            item.update(role="tool", tool_call_id=msg.tool_call_id, status=msg.status, name=msg.name)
        elif msg.name == "team_message":
            item.update(role="team_message", id=msg.id)
        elif msg.name == "background_result":
            item.update(role="background", id=msg.id)
        else:
            item.update(role="user")
            if self.turn_id:
                item["turn_id"] = self.turn_id
        self._append(item)

    def _append(self, item):
        with self.file.open("a", encoding="utf8") as stream:
            stream.write(encode(item))
            stream.flush()
            os.fsync(stream.fileno())

    def rotate(self, summary):
        target = new_segment(self.path, self.file)
        temp = self.path / ".summary.tmp"
        with temp.open("w", encoding="utf8") as stream:
            stream.write(encode(dict(role="summary", content=summary)))
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(target)
        self.file = target
        self.rotated = True
