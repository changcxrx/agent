"""本轮主任务的后台作业。只有主协程在决策边界向父会话写入结果。"""
import asyncio
import json
from dataclasses import dataclass
from uuid import uuid4

from ..workflows.job_log import notification
from langchain_core.tools import tool

from ..monitor import current


@dataclass
class Job:
    agent_id: str
    job_id: str
    member_name: str | None = None
    status: str = "queued"
    worker: asyncio.Task | None = None
    result: str = ""
    delivered: bool = False

    def info(self):
        return dict(member_name=self.member_name, job_id=self.job_id, agent_id=self.agent_id, status=self.status)


class BackgroundJobs:
    def __init__(self):
        self.jobs = {}
        self.log = None
        self.outbox = []  # 自动唤醒可能发生在主模型读取上次结果之前

    def active(self, uid):
        job = self.jobs.get(uid)
        return job and not job.delivered

    def pending(self):
        # 包括模型请求期间刚返回、主模型尚未看到的结果。
        return [job for job in (*self.outbox, *self.jobs.values()) if not job.delivered]

    async def launch(self, uid, execute, *, member_name=None, from_mail=False):
        if self.active(uid):
            previous = self.jobs[uid]
            if not from_mail or not previous.worker.done():
                raise ValueError("该子智能体有未交付的任务")
            self.outbox.append(previous)
        job = Job(uid, str(uuid4()), member_name)
        if self.log:
            self.log.append(job.info())
        self.jobs[uid] = job

        async def run():
            try:
                job.result = await execute(job)
                if job.status == "running":
                    job.status = "completed"
            except asyncio.CancelledError:
                job.status = "cancelled"
                job.result = "本次执行已中断，已发生的外部操作不会自动撤销"
                raise
            except Exception as exc:
                job.status = "failed"
                job.result = "后台执行失败：" + type(exc.__cause__ or exc).__name__

            finally:
                if self.log:
                    self.log.append(dict(**job.info(), result=job.result))

        job.worker = asyncio.create_task(run(), name="child-" + job.job_id)
        # 让子协程登记排队事件，不等待模型或信号量。
        await asyncio.sleep(0)
        return json.dumps(job.info(), ensure_ascii=False)

    async def wait(self, jobs, *, first=False):
        workers = [j.worker for j in jobs]
        if not workers:
            return
        if progress := current.get():
            progress.update("等待后台结果")
        await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED if first else asyncio.ALL_COMPLETED)
        if progress := current.get():
            progress.update("处理后台结果")

    async def drain(self):
        # 等待中的成员也能唤醒其他成员，直到没有新的执行为止。
        while live := [job for job in self.jobs.values() if not job.worker.done()]:
            await self.wait(live)

    def deliver(self, record):
        for job in self.pending():
            if job.worker.done():
                payload = dict(**job.info(), result=job.result)
                record(notification(payload))
                if self.log:
                    self.log.ack(job.job_id)
                job.delivered = True

    async def close(self):
        workers = [job.worker for job in self.jobs.values()]
        for worker in workers:
            if not worker.done():
                worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self.jobs.clear()
        self.outbox.clear()
        self.log = None

    def controls(self):
        def get(uid):
            if uid not in self.jobs:
                raise ValueError("本轮没有该后台智能体")
            return self.jobs[uid]

        @tool
        async def agent_status(agent_id: str = "") -> str:
            """查询本轮后台作业状态。省略 agent_id 列出全部，结果会自动送达。"""
            jobs = [get(agent_id)] if agent_id else self.jobs.values()
            return json.dumps([job.info() for job in jobs])

        @tool
        async def wait_agent(agent_id: str = "") -> str:
            """等待指定后台智能体，省略 ID 则等任意一个。下一轮自动接收已完成结果，不用轮询。"""
            jobs = [get(agent_id)] if agent_id else self.pending()
            await self.wait(jobs, first=True)
            return json.dumps([j.info() for j in jobs if j.worker.done()])

        @tool
        async def interrupt_agent(agent_id: str) -> str:
            """中断本轮指定后台执行，保留已存档记录，不能撤销已发生的外部操作。"""
            job = get(agent_id)
            if not job.worker.done():
                job.worker.cancel()
                await asyncio.gather(job.worker, return_exceptions=True)
            return json.dumps(job.info())

        return [agent_status, wait_agent, interrupt_agent]
