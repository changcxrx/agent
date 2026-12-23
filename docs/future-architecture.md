# 后续智能体架构目录

这些目录仅预留位置，当前没有实现对应功能。

- `context/`：上下文组装、token 预算、消息裁剪及摘要压缩。
- `memory/short_term/`：单次会话状态、消息历史和检查点。
- `memory/long_term/`：跨会话记忆的提取、存储、检索和更新。
- `harness/`：任务计划、执行调度、子智能体委派、执行预算和结果汇总。
- `subagents/`：专门处理不同任务的子智能体定义；调度由 harness 负责。
- `workflows/`：后续使用 LangGraph 定义状态、节点、边和工作流。
- `prompts/`：系统提示词、子智能体提示词和摘要模板。
- `observability/`：运行事件、日志、追踪和消耗统计。
- `evaluation/`：评测任务、指标及执行流程；自动化测试继续放在 `tests/`。

建议先实现会话状态和短期记忆，再处理上下文压缩、跨会话记忆，最后逐步加入子智能体与调度。记忆的存储方式和框架在相应阶段再决定。

参考：
- Deep Agents 架构：https://github.com/langchain-ai/deepagents/blob/main/libs/ARCHITECTURE.md
- LangGraph 持久化：https://docs.langchain.com/oss/python/langgraph/persistence
- Mem0 记忆机制：https://github.com/mem0ai/mem0/blob/main/docs/core-concepts/how-it-works.mdx
