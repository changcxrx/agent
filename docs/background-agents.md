# 实验二 · 一次委派，两次交付

## 先想清楚两个相互独立的选择

- 上下文选择决定子智能体一开始知道什么。isolated、selective、fork 都能搭配前台或后台执行。
- 调度选择决定主智能体何时拿回控制权。task 等待结果。spawn_agent 先拿回身份，之后收到结果。resume_agent 以旧 agent_id 发起新的后台作业，job_id 每次改变。

## 为什么要在发出委派之前取 Fork 快照

假设 prepare 返回的消息依次为系统指令、用户问题、调用 add 的模型消息、结果 35。decision_input = tuple(working) 固定了此刻的消息序列，元组没有递归复制内部对象。之后模型决定调用 spawn_agent，ReActAgent.step 将这次调用写入主会话，但结果尚未返回。复制此刻的 messages 会带入未配对的调用。

tools/task.py 在排队前调用 build_seed 重建决策输入里的消息，然后 Journal.seed 只向新子会话写一次。子会话从自己的 JSONL 反序列化消息。主智能体继续工作时不会改变这份分支。消息快照不包含模型权重、操作系统进程或文件系统副本。

## 跟踪一个后台任务

在页面试试“请用 spawn_agent 在后台委派子智能体用 add 计算 12 加 23，你自己同时用 add 算 7 加 8。收到后台结果后只回复这两个结果。”

1. agent/manus.py 将工具和调度提示交给主模型。tools/task.py 复用上下文策略、会话目录和并发信号量。
2. subagents/background.py 的 launch 用 asyncio.create_task 安排子协程。启动工具返回回执，配对原始 tool_call_id。回执中的成功只表示受理。
3. 主智能体可以继续自己的 think/act。子协程把结果放在 Job 中。后台与前台共用三个子任务执行名额，主智能体不占这个池。
4. Manus.think 在每次 prepare 前调用 deliver。已完成且未交付的 Job 形成一条 background 存档。模型接口使用具名消息 background_result 承载通知。它不作为用户发言回放，也不会算进 selective 的用户编号。超大结果沿用外置机制。
5. 没有其他工作时，wait_agent 用 asyncio.wait 等待，未指定 ID 就等任意一项。等待期间无需循环请求 LLM。agent_status 可以查本轮状态，interrupt_agent 取消指定执行，取消不能撤销已经产生的外部副作用。
6. 如果主模型在收到结果前就想回答，finish 放弃草稿，下一轮等待全部未交付作业并重新决策。有待交付结果时暂不逐字直播主模型草稿。步数上限照常生效，最后一步才发起任务时会保存结果并报告达到上限。
7. 主请求结束或异常退出时清理后台协程。完成通知由主协程写入父会话，子协程不并发写父 JSONL。进程重启不会自动恢复运行现场。过去已存档的历史仍可通过 agent_id 继续。

## 如何证明并发

在 WSL 项目根目录，使用 my_agent 环境运行：

    PYTHONPATH=src python -m unittest discover -s tests -p test_background.py -v

先读 test_parent_works_before_child_returns。子智能体必须等父智能体完成 parent_work，父智能体必须先看到子智能体已启动。若父任务等子任务返回后才继续，这个实验必然超时。另一个事件让后台结果晚于主模型草稿到达，验证草稿不会流式展示、存档或成为最终答案。

参考 [Claude Code 后台完成通知](https://code.claude.com/docs/en/sub-agents)、[LangChain 异步任务控制](https://docs.langchain.com/oss/python/deepagents/async-subagents)、[DeepSeek Harness 的信箱等待](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/tool-subagent-control/README.md)。本实现用本轮作业表作为单向收件箱，尚未实现团队间双向通信。
