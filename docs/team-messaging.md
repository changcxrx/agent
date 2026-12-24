# 实验四 · 谁来唤醒一个已经结束的协程？

在同一个聊天会话中依次发送下面的内容，建议先用一个没有同名成员的新会话。

> 请用 spawn_agent 创建成员 calc，让它用 add 计算 12 加 23。等待完成后只回答数字。

> 请用 spawn_agent 创建成员 sender。只让 sender 调用 send_message 给 calc 发送“用 add 在你上次的计算结果上加 7，把结果作为最终回答”。sender 发完就结束。主智能体不要代发或调用 wake_agent，等所有结果后只回复 calc 的新结果。

第一轮预期得到 35。此时刷新网页，calc 仍在“会话成员”内。第二轮预期得到 42。在“团队通信”展开 sender → calc 查看原文，检查消息里没有 35。在“执行活动”检查 sender 调用 send_message、calc 调用 add，主智能体没有调用 wake_agent。成员 calc 的执行次数应从 1 变为 2。

## 一次请求、一个会话、一次执行

Web 每接到一次用户请求就创建一个 Manus。Manus.run 结束时清理 BackgroundJobs，成员的 Python 对象和协程都无需保留。成员一轮工作结束时已经归还并发名额，可能早于主请求结束。队伍以聊天会话为边界。以下是项目目录下实际的存储位置。

    src/my_agent/memory/short_term/sessions/<主会话ID>/
        members.sqlite3                    成员表 members 和消息表 mail
        <时间戳>.jsonl                      主会话
        subagents/<agent_id>/<时间戳>.jsonl  成员历史

SQLite 的 mail 表首次发信才会创建。每个 recipient_id 对应一个逻辑信箱。新会话使用另一份数据库，不能按其他会话的 ID 发信。姓名用于查找，消息绑定 ID，角色与上下文模式沿用原成员。普通一次性 task 不具有团队通信权限。

## 沿着一次发信读源码

1. src/my_agent/agent/manus.py 创建一条会话内的 MessageBus。tools/task.py 把 wake_for_mail 注册为唤醒回调，并将同一条总线传给具名成员。每次新请求都会重新绑定到本次作业表。
2. teams/message_bus.py 的 sender_tool 只让模型选择 to 和 message。发件人 ID 由程序从当前执行上下文获取。成员可以发给同伴或 @lead。只有主智能体可以给 * 广播，广播覆盖当前可接收的成员，逐人计入额度。
3. MessageBus.send 解析名字、校验身份与额度，再调用 teams/mailbox.py 的 Mailbox.post。广播在同一个 SQLite 事务中写多行。提交成功后才返回带 message_id 的入箱回执。发信人无需等待接收方完成推理。
4. 对于 Idle，执行到这里的仍是发信人的协程。它通过 wake_for_mail 和原有 delegate 创建新的后台作业。BackgroundJobs.launch 中的 asyncio.create_task 让事件循环调度新的协程。即使只有一个名额，发送方仍可结束并释放名额，接收方随后运行。没有后台轮询线程，也不需要让 SQLite 自行启动 Python。
5. 对于 queued、running，沿用原作业。subagents/general.py 的 GeneralSubAgent.think 和主智能体的 Manus.think 在组装上下文之前调用 deliver。各自只取发给自己的未投递消息，按写入顺序追加到自己的 JSONL，再确认投递。若子模型生成最终回答期间又来信，finish 放弃未看到来信的草稿，让下一步处理消息。已有的工具执行不会被强行打断。
6. 进入上下文的消息使用 team_message 标识，独立计入 Token 用量，避免混进聊天记录或 selective 的用户消息编号。邮件内容只作为协作信息，不授予额外工具权限。模型若要直接回复同伴，需要再调用 send_message。后台最终结果仍会自动回到主智能体。
7. subagents/background.py 的 outbox 暂存尚未交付给主智能体的旧结果。drain 会继续等待已启动成员在运行中唤醒的新成员，避免主请求提前结束。前端通过流事件查看投递状态，刷新后从 /api/sessions/{uid}/mail 读取最近 50 条。

## 哪些情况不会自动运行

- 没有用户请求时没有常驻的总线服务。修改数据库不会唤醒成员。服务重启不会重新执行上次任务。未投递邮件保留至该成员下一次执行，必要时由主智能体显式 wake_agent。
- interrupted 和 failed 需要主智能体检查后显式恢复。stopped 不再接信。有未投递消息时要先处理，再关闭成员。
- 已入上下文表示消息已追加至接收方的上下文和存档。它不表示模型一定成功回答，也不保证外部工具恰好执行一次。存档与数据库确认之间发生中断时，通过同一消息 ID 避免在恢复的消息里重复追加。
- 同一请求默认最多投递 12 份，每份最多 2000 字符，防止来回确认耗尽预算。子任务并发上限仍为 3。不同成员之间不共享全部历史。
- 这是单进程、每个主会话独占写入的学习版。尚未实现跨服务消息中间件与共享任务板。

## 对照资料与测试

[Claude Code 团队架构](https://code.claude.com/docs/en/agent-teams)描述了文件信箱和原会话唤醒。[DeepSeek Harness 控制工具](https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/master/packages/subagent/tool-subagent-control/README.md)区分入箱回执、工作中的下一步输入和非活跃成员的恢复。本项目沿用已有 SQLite 与 JSONL，未引入新的服务依赖。

在 my_agent 环境执行下面的命令。测试用可控模型和事件模拟收信时机，避免依赖网络响应速度。

    PYTHONPATH=src python -m unittest discover -s tests -p test_mail.py -v

下一步阅读[实验五 · 共享任务看板](task-board.md)，观察一次任务提交如何通过信箱唤醒下游负责人。
