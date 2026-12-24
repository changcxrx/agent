# 实验一 · 谁能看到什么？

学习目标是能在读代码前预测每次请求包含的消息，再用测试验证。三种策略共用 GeneralSubAgent，区别只发生在新建子会话的起点。

## 在页面上做实验

新建会话，依次发送以下三条消息。示例端口是练习数据，不会改变服务配置。

1. 假设一个练习项目运行在 WSL，端口 6888。
2. 更正，练习项目端口改为 7888，环境不变。
3. 请同一轮调用三次 task。A 独立盲算 3+5。B 只提供项目当前端口，让它拼出本地访问地址。C 逐条核对用户和助手原话，复核端口更正过程，需要完整历史。自行判断各自的上下文传递方式。

在工作区的「执行活动」查看三次委派。标签来自实际工具参数和存档，不从模型回答推断。新增背景仅统计本次注入的消息及其格式开销，排除子智能体提示词、工具定义和委派 prompt。恢复时新增背景为零，读取子会话历史仍然消耗输入 Token。模型可能把历史写进 prompt，因此 isolated 只保证程序不自动复制背景。

## 沿一次模型调用读代码

1. agent/manus.py 的 RULES 描述选择条件，tools/task.py 的 task 声明参数。LLM 在一次回复里可以给三次调用分别填不同参数。
2. context/manager.py 的 prepare() 在完成投影、裁剪和预算校验后保留 decision_input。它是本轮主模型输入的消息边界。随后主模型才会生成 task 调用。如果此时直接复制 parent.messages，可能带入还没有返回值的工具调用，或者读到同批另一项工作的内容。
3. subagents/context_policy.py 的 build_seed() 决定复制什么。isolated 不复制。selective 支持主模型概括的 context_summary 及按倒序编号选择的 user_turns，例如 [2] 表示可见的上一条用户消息，编号 1 是当前消息。摘要前的原话不一定仍然可见。fork 复制有效会话历史、已完成的工具消息对、主会话长期记忆和活动计划快照。主控指令和权限留在父层，子智能体不获得 task、remember、todo 或父会话文件的读取权限。
4. check_budget() 按子智能体自身的工具定义、系统提示词、继承消息和新任务估算。继承超出预算时返回工具错误，请主智能体缩小范围，不静默降级。已有上下文压缩和 [cleared] 占位符不会被反向还原。
5. memory/short_term/store.py 的 Journal.seed() 把一次性的继承消息写到新子会话 JSONL 的首条 inheritance 记录。实际模型输入会还原消息角色。isolated 仍从委派原文开始。后续压缩只操作子会话。通过 agent_id 恢复时只加载子会话当前段，不重新复制父会话。父记忆之后的修改不会同步到既有分支。
6. monitor.py 记录 context_mode、resumed、inherited_tokens，frontend/app.js 的 updateRun() 负责实时显示与历史回放。

## 对照测试

在 my_agent 环境中从项目根目录运行：

    PYTHONPATH=src python -m unittest discover -s tests -p test_subagent.py -v

重点看 test_modes_in_one_batch 和 test_fork_input_and_boundaries。把工具返回值与主模型最后的自然语言总结分开看。判断隔离是否有效，要检查模型实际收到的 messages。

## 参考

- [DeepSeek Harness 的新建与分支](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/team/agent-team/README.md)
- [LangChain 的子智能体输入选择](https://docs.langchain.com/oss/python/langchain/multi-agent/subagents)
- [Claude Code 的独立上下文与 Fork](https://code.claude.com/docs/en/sub-agents)

本阶段只改变委派时的信息边界。团队看板、成员通信和 LangGraph 检查点是后续独立课题。
