"""工具原文保留在存档中，模型只接收大结果的引用。"""
import hashlib
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from langchain_core.tools import tool

from ..context.tokens import count
from ..context.budget import TokenBudget
from ..context.compression import window

RESULT_DIR = Path(__file__).resolve().parent / "tool_result"
PAGE_SIZE = 2000


def context_content(content, call_id, session_id):
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    if count(text) <= TokenBudget.external_limit(window()):
        return content

    # 同一次调用在恢复会话和生成摘要时复用同一个文件。
    digest = hashlib.sha256(f"{call_id}\0{text}".encode()).hexdigest()
    RESULT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = RESULT_DIR / f"{session_id}_{digest}.md"
    if not path.exists() or path.is_symlink():
        with NamedTemporaryFile(dir=RESULT_DIR, delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(text.encode("utf-8"))
                tmp.flush()
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
    return f"工具结果外置，已存放在指定位置：{path}\n需要细节时调用 read_tool_result 分段读取。"


def make_reader(current_session):
    @tool
    def read_tool_result(path: str, offset: int = 0, limit: int = 1000) -> str:
        """读取当前会话外置的工具结果。path 为返回的绝对路径，offset 从 0 开始按字符计，limit 最多 2000 字符。"""
        file = Path(path)
        prefix = re.escape(current_session())
        if (file.parent != RESULT_DIR or file.is_symlink()
                or not re.fullmatch(prefix + r"_[0-9a-f]{64}\.md", file.name)):
            raise ValueError("仅支持当前会话的工具结果文件")
        if offset < 0 or not 1 <= limit <= PAGE_SIZE:
            raise ValueError("offset 必须非负，limit 应在 1 到 2000 之间")
        with file.open(encoding="utf-8", newline="") as stream:
            remaining = offset
            while remaining:
                chunk = stream.read(min(remaining, 65536))
                if not chunk:
                    raise ValueError("offset 超过文件长度")
                remaining -= len(chunk)
            page = stream.read(limit + 1)
        # 读取分片本身不能再次触发外置。
        length = min(limit, len(page))
        while True:
            hint = f"下一页 offset={offset + length}" if len(page) > length else "已到文件末尾"
            result = f"{hint}\n{page[:length]}"
            if count(result) <= TokenBudget.external_limit(window()):
                return result
            length //= 2

    return read_tool_result
