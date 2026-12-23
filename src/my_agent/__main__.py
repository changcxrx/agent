import asyncio
from dotenv import load_dotenv
from .agent.manus import Manus
from .mcp.client import load_mcp_tools
from .models.chat import create_chat_model

async def main():
    load_dotenv()
    try:
        model = create_chat_model()
        mcp_tools = await load_mcp_tools()
        agent = Manus(model, mcp_tools=mcp_tools)
        print(f"已加载 {len(agent.tools)} 个工具，其中 MCP 工具 {len(mcp_tools)} 个。")
        request = input("请输入任务：").strip()
        if request:
            print("\n智能体回答：", await agent.run(request))
        else:
            print("请输入非空任务。")
    except Exception as exc:
        print(f"无法完成任务：{exc}")

if __name__ == "__main__":
    asyncio.run(main())
