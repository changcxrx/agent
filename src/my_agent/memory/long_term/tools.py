from langchain_core.tools import tool
from .store import append_memory

@tool
def remember(content: str) -> str:
    """将用户明确要求记住的内容或反复提到的稳定偏好追加到长期记忆。避免重复；满额时告知用户手动删除。"""
    append_memory(content)
    return "长期记忆已保存。"
