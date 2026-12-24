# My Agent

参考 OpenManus 四层继承结构的学习 demo：BaseAgent 管理消息和执行循环，ReActAgent 定义思考/行动，ToolCallAgent 统一执行工具，Manus 组装工具。模型需支持 OpenAI 兼容工具调用。

## 运行

```bash
conda activate my_agent
cd /root/code/my-agent
python -m pip install -r requirements.txt
cp -n .env.example .env
# 编辑 .env，填写 OPENAI_BASE_URL、OPENAI_API_KEY 和 OPENAI_MODEL
PYTHONPATH=src python -m my_agent
```

默认工具：离线的加法、当前时间、文本统计；联网的城市经纬度查询、当前天气和中文维基百科搜索。城市与天气数据来自 Open-Meteo；网络不可用时会将错误返回模型。

## MCP

DeepWiki 提供免费免认证的远程公开仓库文档查询，详情参见 https://docs.devin.ai/work-with-devin/deepwiki-mcp 。在 .env 中设置 `MCP_ENABLED=true` 和 `MCP_URL=https://mcp.deepwiki.com/mcp` 即可启用，启动时会加载其工具。可尝试询问“介绍 langchain-ai/langchain 的项目结构”。开启后需要联网；启动加载失败会报错，可设置 false 关闭。每次工具调用建立新的 MCP 会话，适合无状态服务。远程工具接收的参数会发送到对应服务，模型服务也会收到工具描述与结果。

## 测试

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

本项目目前使用手写异步循环和 LangChain 模型/工具接口；LangGraph 可在后续加入。

## 网页对话

配置好 `.env` 后，在项目目录运行：

```bash
conda activate my_agent
cd /root/code/my-agent
PYTHONPATH=src python -m my_agent.web
```

在浏览器中打开 http://localhost:6888 。页面为三栏布局：左侧会话列表，中间对话流，右侧工作区常驻显示主线计划、执行活动（主/子智能体的步骤、工具调用与 token 消耗）和上下文用量。回答按 token 流式输出并以 Markdown 渲染（渲染库已随仓库内置在 `frontend/vendor/`，无需安装前端依赖）。窄屏（<1024px）默认收起工作区，用对话区左上角的 ◫ 按钮展开。服务默认在 WSL 的 127.0.0.1:6888 监听，通过 WSL 本机端口转发从 Windows 访问；用 Ctrl+C 停止服务，或停止运行中的进程。刷新页面不会中断已提交的任务。

## 长期记忆

网页右上角的“长期记忆”可以查看、编辑和保存 Markdown。智能体也可以通过 `remember` 工具追加用户明确要求记住的内容或反复提及的稳定偏好。文件保存在 `src/my_agent/memory/long_term/memory.md`，每次调用模型前都会重新加载。最大长度为 8,000 个 Unicode 字符，满额时请在页面手动删除内容后再添加。记忆文件已加入 `.gitignore`，请自行备份；当前是所有会话共享的一份本地记忆，内容会发送给配置的模型服务商。

## 网页短期记忆

请求传 session_id 和 message。会话按 UUID 隔离，存放在 src/my_agent/memory/short_term/sessions/<UUID>/<YYYYMMDDHHMMSSffffff>.jsonl（WSL 本地时间，末六位为微秒）。
完整聊天可回看，模型只读取最新段。每次模型决策前估算消息（含长期记忆）和工具定义的总量。
在 .env 配置 MODEL_CONTEXT_TOKENS（默认 8192，请改为模型实际上下文长度）与 TOKEN_ENCODING（默认 cl100k_base，加载失败用 UTF-8 字节数保守估算）。
估计达到 90% 或点击全量压缩时，用同一模型分块生成摘要，成功才新建段。摘要任务只读取会话记录，避免混入长期偏好。
旧段不自动清理。单用户本地运行，CLI 仍是单次任务。

## 工具结果外置

单次工具输出超过 20,000 token 时，原文保存到 src/my_agent/tools/tool_result/ 下的 Markdown 文件。
模型只收到绝对路径，可用 read_tool_result 按字符偏移读取，每次最多 2,000 字符。
普通对话、历史恢复和全量压缩共用这一规则。JSONL 继续保存原始工具消息。
计数使用 TOKEN_ENCODING，分词器不可用时按 UTF-8 字节数保守估算。
