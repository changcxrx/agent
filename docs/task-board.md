# 实验五 · 从一张开放任务到自动唤醒复核员

## 试一次完整的交接

打开 http://localhost:6888，新建一条会话，分两次发送以下消息。

> 请用 spawn_agent 创建成员 checker，职责是复核计算。只让它回答就绪然后空闲，等它结束。

> 演示 TaskBoard。先建立开放任务 A，要求用 add 算 12 加 23，完成后把合计写进 result。再建 B，依赖 A，指派给 checker，要求读取前置成果并用 add 加 7，提交结果。最后用 spawn_agent 创建 calc，让它自主查看并领取开放的 A。不要代做，等成员完成后读取看板并汇报。

观察三个面板。共享任务看板显示归属与成果，团队通信会出现 @board 发给 checker 的消息，执行活动列出每个成员调用的工具。任务短时中间状态可能一闪而过。新会话中预期如下。

|阶段|任务 A|任务 B|
|---|---|---|
|创建|v1 开放领取|v1 指派给 checker，等待 #1|
|calc 领取|v2 进行中|仍然等待 #1|
|calc 回填 35|v3 已完成|v1 就绪，发送通知|
|checker 领取|已完成|v2 进行中，inputs 包含 35|
|checker 回填 42|已完成|v3 已完成|

B 从等待变为就绪时仍是 v1。它的依赖列表没有改动，变化的是 A 的完成状态。每次读取及领取都重新推导 blocked_by。B 的模型能直接使用结构化前置结果，不需要复制 A 的上下文。

## 哪些数据放在哪里

|组件|适用问题|数据来源|
|---|---|---|
|todo|主智能体下一步做什么，压缩后如何继续|todo.json，活动计划固定加入上下文，全部完成后关闭|
|TaskBoard|谁负责、谁可开始、上游交了什么|主会话 members.sqlite3 的 team_tasks 表，按需读取，完成后保留|
|MessageBus|如何让负责的成员注意到一项新工作|mail 表和当前请求的调度器|
|BackgroundJobs|当前执行有没有返回|本轮内存作业表|

一个成员的 agent_id 可以对应多张 task_id，每次启动执行有独立的 job_id。成员 Idle 或作业 completed 并不证明任务卡已经完成。负责人必须实际提交成果，主智能体应检查成果是否满足验收标准。聊天历史 JSONL 仍只追加，不随看板状态覆盖。

## 按执行顺序读源码

1. agent/manus.py 的 RULES 引导主模型按交付物划分。能够独立核验的任务可以并行，需要消费另一项成果的任务用 depends_on。写同一资源的任务也应显式排序。程序无法自动推断未声明的业务依赖。
2. tools/team_tasks.py 负责暴露模型工具。team_task_create 仅主智能体使用，可填已有负责人或留空。team_task_list(available_only=True) 过滤成员自己能领的卡。team_task_get 返回验收要求和 inputs。team_task_update 统一接收动作及 expected_revision。调用者 ID 取自运行时。
3. teams/task_board.py 按任务 ID 在主会话内读写。团队共享同一张表，模型只按需拿工具结果。普通 task 创建的一次性分支不接入看板。团队成员仅在当前任务要求协作时参与。
4. teams/task_board.py 的 dependencies 从新前置任务向上遍历，如果遇到自身则拒绝改动。也拒绝不存在或重复的 ID。只有全部前置卡 completed 时才能领取。失败卡由主智能体核实后 retry，回到开放待办，依赖它的卡仍需等待。
5. subagents/registry.py 的 connection(True) 在读取前取得 SQLite 写事务。TaskBoard.update 重新检查版本、状态、身份、依赖，最后带 task_id 和 revision 更新。若两人都看到 v1，仅第一笔有效提交变成 v2。另一人得到版本冲突，重新查看任务再做选择。事务在模型推理和消息发送之前结束。
6. tools/team_tasks.py 的 publish 在提交后更新前端。已指派且刚就绪的任务触发 teams/message_bus.py 里的 notify_tasks，同一人同批通知合并。空闲成员按原 ID 恢复，工作中的成员下一步处理。开放卡由成员主动挑选，主智能体可以用 spawn_agent 或 send_message 邀请成员参与。看板本身没有常驻轮询。

## 状态和权限

- claim 由成员或主智能体为自己执行。指派仅保留领取资格，不能跳过 claim。成功后才能做业务操作。模型必须根据回执判断，不能把领取与依赖领取成功的动作放在同一批。
- complete 和 fail 都要求当前执行中的负责人填写 result。已完成结果固定，避免下游依据发生变化。返工时新建任务。
- assign、set_dependencies 仅主智能体可操作待办卡。后者整体替换依赖列表。release 可由负责人或主智能体释放任务，若负责人仍在执行，主智能体先中断并核实副作用。中断本身不会自动释放任务。仍有待办或进行中任务的成员不能关闭。
- 版本机制只能确保一张卡只有一个有效的领取者。不同卡可能涉及相同文件或服务，数据库无法替外部操作加锁。执行过的操作也不会因中断而撤销。
- 每个会话最多 128 张卡，包含已完成卡。任务说明最多 1500 字，结果最多 2000 字。看板通知共用每轮 12 份通信额度。写库与发信是两个步骤，通知失败会反馈 warnings，先查卡再通知。重启后看板仍在，系统不会擅自重放未完成工作。

## 复现实验

在 my_agent 环境、项目根目录运行以下命令。测试无需真实大模型。

    PYTHONPATH=src python -m unittest discover -s tests -p test_board.py -v

重点读 test_simultaneous_claim_with_independent_connections 和 test_open_claim_auto_wakes_dependent_with_one_slot。前者用两个线程在同一版本处同步后竞争写入。后者故意只留一个执行名额，验证上游不必等待下游完成才能退出。

参考 [DeepSeek Harness 团队任务机制](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/team/agent-team/README.md)、[Claude Code 团队分工](https://code.claude.com/docs/en/agent-teams) 和 [SQLite 写事务](https://sqlite.org/lang_transaction.html)。本项目采用主智能体统一建卡，并在任务就绪时为指定成员自动发送消息，这两点属于本项目的调度选择。

下一步阅读[实验六 · 从检查点继续主智能体的执行](langgraph-resume.md)。
