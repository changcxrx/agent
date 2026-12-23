import os
from langchain_mcp_adapters.client import MultiServerMCPClient

async def load_mcp_tools():
    """按环境配置加载远程 MCP 工具；默认不连接。"""
    if os.getenv("MCP_ENABLED", "false").lower() not in {"1", "true", "yes"}:
        return []
    url = os.getenv("MCP_URL", "https://mcp.deepwiki.com/mcp").strip()
    if not url.startswith(("https://", "http://")):
        raise ValueError("MCP_URL 必须是 HTTP(S) 地址")
    client = MultiServerMCPClient({"deepwiki": {"transport": "streamable_http", "url": url}})
    return await client.get_tools()
