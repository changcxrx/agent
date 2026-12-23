"""持久化 Markdown 记忆；锁和版本号防止并发更新覆盖。"""
import fcntl
import hashlib
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

MAX_CHARS = 8000
MEMORY_FILE = Path(__file__).with_name("memory.md")
LOCK_FILE = MEMORY_FILE.with_suffix(".lock")

class MemoryConflict(Exception):
    pass

@contextmanager
def locked():
    with LOCK_FILE.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)

def _read():
    return MEMORY_FILE.read_text(encoding="utf-8") if MEMORY_FILE.exists() else ""

def _version(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()

def read_memory():
    with locked():
        content = _read()
        return {"content": content, "version": _version(content), "max_chars": MAX_CHARS}

def _write(content):
    if len(content) > MAX_CHARS:
        raise ValueError(f"长期记忆超过 {MAX_CHARS} 字符，请在页面手动删除部分内容后再保存或添加。")
    fd, filename = tempfile.mkstemp(dir=MEMORY_FILE.parent, prefix=".memory-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(filename, MEMORY_FILE)
    finally:
        if os.path.exists(filename):
            os.unlink(filename)

def save_memory(content, version):
    with locked():
        if _version(_read()) != version:
            raise MemoryConflict("记忆已被其他操作修改，请重新打开后再编辑。")
        _write(content)
        return {"content": content, "version": _version(content), "max_chars": MAX_CHARS}

def append_memory(content):
    content = content.strip()
    if not content:
        raise ValueError("记忆内容不能为空。")
    with locked():
        current = _read()
        _write(current.rstrip() + ("\n" if current.strip() else "") + "- " + content + "\n")
