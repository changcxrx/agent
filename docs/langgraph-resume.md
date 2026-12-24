# 实验六 · 从检查点继续主智能体的执行

## 亲眼看一次暂停

1. 打开 http://localhost:6888，新建会话。在右侧「执行流程 · LangGraph」勾选「首次调用工具前暂停」。
2. 输入“先用 add 算 12 加 23，再用 add 在上次结果上加 7。只回答最终数字。” 如果模型没有提出工具调用，本轮没有暂停点。
3. 第一次决策结束，观察 gate、步数、工具名和检查点编号。此时第一批工具尚未调用。刷新页面或重启服务，回到相同会话。
4. 点击「继续执行」。预期看到 42，用户提问只出现一次。此选项只在每轮第一批工具之前暂停一次，后续批次正常执行。它是教学断点，并非逐工具授权或权限沙箱。
5. 再试一次，改选「结束本轮」。挂起流程结束，原消息和已有外部操作均保留。需继续原目标时可另发新请求。挂起时禁止新请求覆盖现场，也禁止手动压缩。

## 先问清保存的是什么

|位置|负责的事实|
|---|---|
|会话目录的时间戳 JSONL|模型和用户实际说了什么，工具产生了什么原始结果。新分段可从历史摘要开始|
|members.sqlite3|成员状态、消息投递、任务依赖及归属|
|todo.json|主线活动计划|
|jobs/<turn_id>.jsonl|作业受理、结束结果及主智能体是否已接收|
|checkpoints.sqlite3|LangGraph 保存的流程状态、下一节点、挂起信息与检查点历史|

每个主会话目录分别位于 src/my_agent/memory/short_term/sessions 下。thread_id 等于主会话 ID，用于在该会话的检查点库中定位流程。turn_id 区分每一次用户输入，恢复沿用原 turn_id。checkpoint_id 区分同一流程的保存点，前端只允许继续最新挂起点。agent_id 是成员身份，job_id 是该成员某次后台执行，task_id 是共享看板的任务编号。

## 沿着代码阅读

- web.py 的 chat 先取得主会话锁。正常网页会话将 Journal 绑定到 Manus，调用 Manus.run。重新启动的服务不会自行消费模型额度，用户明确点击继续才恢复。
- agent/manus.py 的 run 把带持久化日志、无额外内存 history 的主会话交给 workflows/runtime.py。没有 Journal 的临时 CLI、额外传入 history 的传统调用和 GeneralSubAgent 继续使用 BaseAgent.run 原循环。
- Workflow.compile 用 StateGraph 声明调度关系。原 ReActAgent.step 里的决策和行动在图中分开，形成可保存的边界。ToolCallAgent 仍负责 LangChain 的模型、消息和工具协议。Manus.think、act 和 finish 仍负责团队通信、工具并发以及核对结果。
- begin 只追加一次用户问题。think 先处理后台结果和来信，再调用原有 ContextManager 与模型。若有工具，走 gate 或直接 act。若无工具，走 respond。respond 发现仍有后台作业或需要复核时，会返回下一轮 think。达到业务步数限制进入 limit_hit。closed 负责结束。
- 一个图节点不等于一轮模型决策。只有 think 才增加业务步数。LangGraph 的 recursion_limit 是额外的图调度上限。
- State 存储原任务、步数上限、已用步数、待执行决定、复核标志、通信计数等可序列化值。需要 selective 或 fork 时保留当次决策输入，避免恢复后继承不同的历史。它不序列化模型客户端、网络连接、锁和协程。检查点可能包含敏感的工具参数与会话内容，应与原始消息同样保护。

## 怎么恢复

本项目使用官方 AsyncSqliteSaver，调用 graph.ainvoke 时指定 durability="sync"。图执行到可持久化边界时，先保存再进入下一步。graph.aget_state 取得的 values 是业务状态，next 是待执行的节点，tasks 可以包含中断信息。以第一个工具调用为例，执行轨迹如下。

    START → begin → think → gate 暂停
    继续  → gate  → act   → think → act → think → respond → closed → END

主动暂停使用 interrupt，恢复传入 Command(resume=True)。gate 会从开头重新进入，因此中断前只构造展示信息。发生异常则以同一个 thread_id 和 None 继续未完成节点。不要再次传入原用户问题。ContextManager.restore 重新加载最近 JSONL 分段及 todo，不重复写用户消息。

检查点与业务写入之间还有时间差。act 在执行之前给调用记录写入 turn、step 组成的 flow_key。若恢复时该批工具都有结果，直接使用原结果。如果已有调用记录但结果不完整，保守地将本轮标为 uncertain 并停止，请先核对真实业务状态。这个规则适用于整批工具，即使其中部分可能尚未开始也不盲目重做。未保存的模型请求仍可能再次计费。外部系统的严格去重需要外部接口提供幂等能力。

后台作业先写受理记录，完成后写结果。主协程把结果追加到父会话 JSONL 后写交付确认。恢复时用 job_id 核对，补发未交付结果。没有结束收据的作业视为中断，不自动重跑。成员仍可按原 ID 和历史显式恢复。共享任务所有权与信箱状态从当前 SQLite 读取，不随流程检查点回滚。成员协程内部暂没有独立的 LangGraph 断点。

## 接口与验证

- GET /api/sessions/{uid}/workflow 查询流程状态。执行期间主会话独占锁仍有效，实时进度从现有聊天事件流读取。
- POST /api/chat 或 /api/chat/stream 新增可选 pause_before_tools。恢复时只提交 session_id 和 resume，后者为当前 checkpoint_id。
- POST /api/sessions/{uid}/abandon 提交 checkpoint_id 结束挂起流程。过期 ID、重复恢复及挂起期间的新请求返回 409。

在 my_agent 环境、项目根目录执行以下命令。测试用可控模型模拟故障，不需要真实模型凭据。

    PYTHONPATH=src python -m unittest discover -s tests -p test_workflow.py -v
    PYTHONPATH=src python -m unittest discover -s tests

参考 [LangChain 与 LangGraph](https://docs.langchain.com/oss/python/langchain/overview)、[Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview)、[LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)、[中断与重新进入](https://docs.langchain.com/oss/python/langgraph/interrupts) 和 [异步 SQLite 保存器](https://reference.langchain.com/python/langgraph.checkpoint.sqlite/aio/AsyncSqliteSaver)。
