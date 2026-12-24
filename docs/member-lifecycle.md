# 实验三 · 同一个成员，两次执行

在同一会话依次发送两条消息。

1. 请用 spawn_agent 创建成员 calc，职责是计算员。让它用 add 计算 12 加 23，等它返回后告诉我结果。
2. 请用 wake_agent 唤醒 calc。只给它一句“请用 add 在上次的结果上加 7”，不要在委派内容中提供之前的答案。

第一轮结束后观察侧栏的“会话成员”。刷新页面，再发送第二条。预期同一个成员从空闲回到排队或执行中，最后重新空闲，次数从 1 变成 2。任务很快时中间状态可能一闪而过。监控中两次执行的 job_id 不同，agent_id 相同。第二轮能得到 42 的关键是子会话自己保存了 35。

## 先区分成员、作业与历史

|要回答的问题|到哪里读|保留多久|
|---|---|---|
|calc 是谁，有什么职责，现在能否接活|subagents/registry.py 的 AgentRegistry，在主会话目录的 members.sqlite3 里查找|跨请求，关闭后仍可查看|
|这一次计算有没有完成，结果交付过了吗|subagents/background.py 的 BackgroundJobs，按 job_id 区分执行|内存作业表只活到本次主请求结束，执行监控和交付消息另有存档|
|上次算出了什么|子会话 subagents/<agent_id>/ 下的 JSONL，Journal.load 加载当前分段|跨请求，历史只追加，压缩后从最新摘要分段起步|

同一成员一次只接一个作业。成员 idle 表示这一轮运行已经结束，结果可能还在等待主智能体读取。Manus.think 会在下一次模型决策前交付结果，交付前不能重复派活。完成执行并不保证业务答案正确，仍需主智能体核对。

## 逐步读源码

1. agent/manus.py 的 RULES 告诉主模型何时创建、唤醒、查询和关闭。模型选择工具，程序校验操作。role 写入子智能体的系统提示词，仅描述职责，不增加工具权限。
2. tools/task.py 的 spawn_agent 建立独立子会话。首次传入的 isolated、selective 或 fork 决定它从什么背景开始。AgentRegistry.create 校验本会话内名字唯一，保存身份。若省略名字，程序会生成短名。
3. teams/teammate_manager.py 的 execution 进入 queued。有可用并发名额后变为 running。正常完成进入 idle，程序异常或到达步数上限进入 failed，取消执行进入 interrupted。状态更新核对当前状态和作业编号，旧作业不能覆盖新作业。
4. 作业完成时归还信号量，协程结束。空闲时没有等待循环、轮询或模型调用。这里的“等待”只意味着成员可以接受下一次调度。
5. wake_agent 按名字或 ID 在本会话查名册，和 resume_agent 共用 delegate。它重新构造 GeneralSubAgent 和 ContextManager，读取该成员原有的子会话历史，加入新任务并给它新的 job_id。不会每次重新复制主会话，亦不会恢复 Python 函数当时执行到的那一行。
6. list_agents 查询名册，agent_status 查询本轮作业。interrupt_agent 中断本轮执行，不能撤销外部副作用。idle、failed、interrupted 都可以再接任务，或用 shutdown_agent 关闭。stopped 不允许恢复。旧名可以复用，新成员会获得全新 ID 和历史。
7. web.py 启动时尝试取得每个有名册的主会话锁。仅把无人持锁的遗留 queued、running 标记为 interrupted。不会擅自重新执行上次可能已生效的工具。前端用流事件更新名单，刷新后用 members 接口重新读取。

## 设计边界

学习版默认每个主会话最多 5 位未关闭成员，单个 Web 服务进程最多并发 3 个子任务。成员额度和执行名额分开计算。普通 task 与旧版子会话仍可通过 agent_id 继续，不会自动加入名册。传入已登记成员 ID 时，前台 task 和后台 resume_agent 都遵守成员状态检查。

[Claude Code 团队](https://code.claude.com/docs/en/agent-teams)提供按名称联系成员的交互思路。[DeepSeek Harness 子智能体控制](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/tool-subagent-control/README.md)区分成员身份和驻留状态。第三阶段选用显式唤醒。接着阅读[实验四](team-messaging.md)，了解如何在此基础上实现成员间信箱与自动唤醒。

在项目根目录用 my_agent 环境运行以下命令，测试不请求真实大模型。

    PYTHONPATH=src python -m unittest discover -s tests -p test_members.py -v
