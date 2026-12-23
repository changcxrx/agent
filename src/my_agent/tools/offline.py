from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from langchain_core.tools import tool

@tool
def add(a: float, b: float) -> float:
    """计算两个数字的和。"""
    return a + b

@tool
def current_time(timezone: str = "local") -> str:
    """获取当前时间；timezone 为 local 或 IANA 时区如 Asia/Shanghai。"""
    try:
        now = datetime.now().astimezone() if timezone == "local" else datetime.now(ZoneInfo(timezone))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"无效时区: {timezone}") from exc
    return now.isoformat(timespec="seconds")

@tool
def text_statistics(text: str) -> str:
    """统计文本的字符数、非空白字符数与行数。"""
    return f"字符数: {len(text)}，非空白字符数: {sum(not c.isspace() for c in text)}，行数: {len(text.splitlines())}"
