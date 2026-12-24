"""把一次可恢复的子任务封装成主智能体的本地工具。"""
import json
from ..monitor import track
from ..subagents.context_policy import Mode, build_seed, check_budget
from uuid import UUID, uuid4
from contextlib import nullcontext

from langchain_core.tools import tool

from ..memory.short_term import store
from ..subagents.general import GeneralSubAgent


TASK_CONCURRENCY = 3


def task_batches(calls):
    """连续委派可以并发。查询、普通工具和重复恢复同一会话时先等上一批。"""
    batch = []
    active_ids = set()
    for call in calls:
        args = call["args"]
        delegate = call["name"] == "task" and str(args.get("prompt", "")).strip()
        uid = args.get("agent_id")
        if uid is not None:
            try:
                uid = UUID(str(uid))
            except ValueError:
                delegate = False
        if batch and (not delegate or uid in active_ids):
            yield batch
            batch = []
            active_ids.clear()
        if not delegate:
            yield [call]
            continue
        batch.append(call)
        if uid is not None:
            active_ids.add(uid)
    if batch:
        yield batch


def make_task_tools(parent, mcp_tools, slots, jobs, teammates, bus):
    @tool
    async def task(prompt: str = "", agent_id: str | None = None,
                   context_mode: Mode | None = None, context_summary: str = "",
                   user_turns: list[int] | None = None) -> str:
        """委派子任务。prompt 写目标与交付要求。独立任务可同轮并发。
        isolated 默认只传任务。selective 提供 context_summary 或 user_turns
        （可见用户消息倒序编号，1 为当前，2 为上一条，不含历史摘要）。
        fork 继承本轮决策之前的有效背景、历史消息及工具结果，不继承权限。
        恢复只传原 agent_id 与新 prompt。无参数列出所有子会话存档，成员状态用 list_agents 查询。返回 agent_id、context_mode 和 result。"""
        return await delegate(prompt, agent_id, context_mode, context_summary, user_turns, False)

    @tool
    async def spawn_agent(prompt: str, name: str = "", role: str = "", context_mode: Mode = "isolated",
                          context_summary: str = "", user_turns: list[int] | None = None) -> str:
        """新建后台成员，name 为会话内唯一短名，role 为职责。上下文同 task。完成后自动通知并空闲，可按名唤醒。"""
        return await delegate(prompt, None, context_mode, context_summary, user_turns, True, name, role)

    @tool
    async def resume_agent(agent_id: str, prompt: str) -> str:
        """用已有子智能体的历史在后台继续新任务。中断后从存档追问，不重放未完成工具。"""
        return await delegate(prompt, agent_id, None, "", None, True)

    @tool
    def list_agents() -> str:
        """查看本会话成员的名字、角色、agent_id 和生命周期状态。"""
        return json.dumps(teammates.registry.members(), ensure_ascii=False)

    @tool
    async def wake_agent(name: str, prompt: str) -> str:
        """按成员名或 ID 唤醒空闲、失败或中断成员，在原有子会话后台执行新任务。"""
        member = teammates.resolve(name)
        return await delegate(prompt, member["agent_id"], None, "", None, True)

    @tool
    async def shutdown_agent(name: str) -> str:
        """按名称或 ID 永久关闭非活跃成员，保留存档。先中断正在执行的作业。"""
        if bus.mailbox.read(teammates.resolve(name)["agent_id"]):
            raise ValueError("该成员还有待投递的消息，请先唤醒处理")
        return json.dumps(teammates.shutdown(name), ensure_ascii=False)

    async def wake_for_mail(uid):
        previous = jobs.jobs.get(uid)
        if previous and not previous.worker.done():
            return  # 刚登记、尚未进入 queued 的执行也会自动收信
        await delegate("收到团队来信，请根据下方新消息和职责处理。", uid, None, "", None,
                       True, from_mail=True)

    bus.wake = wake_for_mail

    async def delegate(prompt, agent_id, context_mode, context_summary, user_turns,
                       background, name="", role="", *, from_mail=False):
        root = store.ROOT / parent.session_id() / "subagents"
        prompt = prompt.strip()
        summary = context_summary.strip()
        turns = user_turns or []
        if not prompt:
            if background or agent_id is not None or context_mode or summary or turns:
                raise ValueError("委派或恢复需要提供 prompt")
            return json.dumps(store.listing(root=root), ensure_ascii=False)

        mode = context_mode or "isolated"
        uid = None
        if agent_id is not None:
            uid = str(UUID(agent_id))
            folder = root / uid
            if not folder.is_dir() or folder.is_symlink():
                raise ValueError("当前会话中找不到该子智能体，请调用无参数 task 查询")
            first = next(store.rows(store.segments(folder)[0]), {})
            mode = first.get("mode", "isolated")
            if summary or turns or (context_mode and context_mode != mode):
                raise ValueError("恢复沿用原分支，请只传 agent_id 与 prompt；切换模式需新建")

        member = teammates.registry.find(uid) if uid else None
        if member and member["status"] == "stopped":
            raise ValueError("该成员已关闭，不能恢复；可创建新成员")
        if member and member["status"] in ("running", "queued"):
            raise ValueError("该成员正在工作，请先 wait_agent")
        if background and uid is None:
            identity = teammates.identity(name, role)
        else:
            identity = member
        child = GeneralSubAgent(parent.raw_model, None, mcp_tools, identity=identity,
                                bus=bus if identity else None)
        seed = []
        inherited = 0
        if uid is None:
            # 调度前冻结分支，避免排队期间父会话进入下一轮。
            seed = build_seed(parent, mode, summary, turns)
            inherited = check_budget(child.context, seed, prompt)
            def allocate():
                new_uid = store.create(root=root)
                if seed:
                    with store.session(new_uid, root=root) as journal:
                        journal.seed(mode, prompt, seed)
                return new_uid

            if background:
                member = teammates.register(identity, mode, allocate)
                uid = member["agent_id"]
            else:
                uid = allocate()
        elif jobs.active(uid) and not from_mail:
            raise ValueError("该智能体仍有后台任务，请先 wait_agent")

        async def execute(job=None):
            job_id = job.job_id if job else str(uuid4())
            lifecycle = teammates.execution(uid, job_id, child) if member else nullcontext()
            with lifecycle:
                return await work(job, job_id)

        async def work(job, job_id):
            with track(prompt, uid, context_mode=mode, resumed=agent_id is not None,
                       background=background, job_id=job_id,
                       member_name=member["name"] if member else None) as progress:
                async with slots:
                    if member:
                        teammates.running(uid, job_id)
                    if job:
                        job.status = "running"
                    if progress:
                        progress.update("启动中", inherited_tokens=inherited)
                    with store.session(uid, root=root) as journal:
                        child.journal = journal
                        try:
                            result = await child.run(prompt)
                        except Exception as exc:
                            raise RuntimeError(f"子任务中断，可用 agent_id={uid} 恢复（{type(exc).__name__}）") from exc
                        if job and child.limit_reached:
                            job.status = "step_limit"
                        return result

        if background:
            return await jobs.launch(uid, execute, from_mail=from_mail, member_name=member["name"] if member else None)
        result = await execute()
        return json.dumps({"agent_id": uid, "context_mode": mode, "result": result}, ensure_ascii=False)

    return [task, spawn_agent, resume_agent, list_agents, wake_agent, shutdown_agent, *jobs.controls()]
