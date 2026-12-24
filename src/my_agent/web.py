import asyncio
import json
from .monitor import Archive, current, events, history, track
from fastapi.responses import StreamingResponse
from pathlib import Path
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .memory.long_term.store import read_memory, save_memory, MemoryConflict
from .agent.manus import Manus
from .workflows import runtime
from .tools.task import TASK_CONCURRENCY
from .subagents.registry import AgentRegistry
from .teams.teammate_manager import recover_members
from .teams.mailbox import Mailbox
from .teams.task_board import TaskBoard
from .mcp.client import load_mcp_tools
from .models.chat import create_chat_model

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"

@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv()
    recover_members()
    app.state.task_slots = asyncio.Semaphore(TASK_CONCURRENCY)
    yield

app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

from uuid import UUID
from fastapi.responses import JSONResponse
from .memory.short_term import store


class ChatRequest(BaseModel):
    session_id: UUID
    message: str = Field(default="", max_length=4000)
    pause_before_tools: bool = False
    resume: str | None = Field(default=None, min_length=1, max_length=100)


class CheckpointRequest(BaseModel):
    checkpoint_id: str = Field(min_length=1, max_length=100)


@app.get("/api/sessions/{uid}/workflow")
async def workflow_status(uid: UUID):
    with store.session(uid) as log:
        return await runtime.status(log.path)


@app.post("/api/sessions/{uid}/abandon")
async def abandon(uid: UUID, request: CheckpointRequest):
    with store.session(uid) as log:
        return await runtime.abandon(log, request.checkpoint_id)


@app.exception_handler(store.SessionError)
async def session_error(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.get("/api/sessions")
def sessions():
    return store.listing()


@app.post("/api/sessions")
def new_session():
    return {"id": store.create()}


@app.get("/api/sessions/{uid}")
def transcript(uid: UUID):
    with store.session(uid) as log:
        items = list(log.transcript())
        for item in items:
            if item.get("turn_id"):
                contexts = []
                runs = history(log.path, item["turn_id"], contexts)
                if contexts:
                    item["contexts"] = contexts
                if runs:
                    item["monitor"] = runs
        return items


def member_registry(uid):
    folder = store.ROOT / str(uid)
    if not folder.is_dir() or folder.is_symlink():
        raise store.SessionError("会话不存在")
    return AgentRegistry(folder)


@app.get("/api/sessions/{uid}/members")
def members(uid: UUID):
    return member_registry(uid).members()


@app.get("/api/sessions/{uid}/board")
def task_board(uid: UUID):
    return list(TaskBoard(member_registry(uid)).snapshot().values())


@app.get("/api/sessions/{uid}/mail")
def mail(uid: UUID):
    return Mailbox(member_registry(uid)).read()


@app.get("/api/sessions/{uid}/plan")
def get_plan(uid: UUID):
    path = store.ROOT / str(uid) / "todo.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except ValueError:
        raise HTTPException(502, "任务清单文件损坏，请删除 todo.json 后重试。")


@app.post("/api/sessions/{uid}/compact")
async def compact(uid: UUID):
    with store.session(uid) as log:
        try:
            if (await runtime.status(log.path))["resumable"]:
                raise store.SessionError("请先继续或结束挂起的流程，再全量压缩")
            agent = Manus(create_chat_model(), mcp_tools=await load_mcp_tools(),
                          task_slots=app.state.task_slots)
            turn = next((item.get("turn_id") for item in reversed(list(log.transcript()))
                         if item["role"] == "user"), None)
            captured = asyncio.Queue()
            token = events.set(Archive(log, captured, turn) if turn else captured)
            try:
                summary = await agent.context.compact_session(log)
            finally:
                events.reset(token)
        except store.SessionError:
            raise
        except Exception as exc:
            raise HTTPException(502, "摘要生成失败，原存档已保留，请检查模型配置和网络。") from exc
        return {"summary": summary, "contexts": [captured.get_nowait() for _ in range(captured.qsize())]}


class MemoryUpdate(BaseModel):
    content: str
    version: str

@app.get("/api/memory")
def get_memory():
    return read_memory()

@app.put("/api/memory")
def put_memory(request: MemoryUpdate):
    try:
        return save_memory(request.content, request.version)
    except MemoryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.get("/")
async def index():
    return FileResponse(FRONTEND / "index.html")

@app.post("/api/chat")
async def chat(request: ChatRequest):
    if request.resume and (request.message.strip() or request.pause_before_tools):
        raise HTTPException(status_code=422, detail="恢复时不能更换原任务")
    if not request.resume and not request.message.strip():
        raise HTTPException(status_code=422, detail="消息不能为空。")
    try:
        with store.session(request.session_id) as log:
            info = await runtime.status(log.path)
            if request.resume:
                if not info["resumable"] or request.resume != info.get("checkpoint_id"):
                    raise store.SessionError("检查点已变化，请刷新页面")
            elif info["resumable"]:
                raise store.SessionError("本会话仍有挂起任务，请先继续或结束本轮")
            agent = Manus(create_chat_model(), mcp_tools=await load_mcp_tools(),
                          task_slots=app.state.task_slots)
            agent.journal = log
            token = events.set(Archive(log, events.get(), info["turn_id"] if request.resume else None))
            try:
                # 主智能体也纳入监控，执行活动面板需要它的运行事件。
                with track(request.message or "继续上次任务", None) as progress:
                    reply = await agent.run(request.message, pause=request.pause_before_tools, resume=request.resume)
                    if agent.workflow["resumable"] and progress:
                        progress.data["paused"] = True
            finally:
                events.reset(token)
            result = {"reply": reply, "compressed": log.rotated}
            if agent.workflow["resumable"]:
                result["workflow"] = agent.workflow
            return result
    except store.SessionError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="智能体调用失败，请检查模型服务和网络连接。") from exc


# 刷新页面只断开流，已提交的任务继续写入会话。
workers = set()


async def stream_chat(request):
    queue = asyncio.Queue()

    async def produce():
        events.set(queue)
        try:
            queue.put_nowait({"result": await chat(request)})
        except (HTTPException, store.SessionError) as exc:
            queue.put_nowait({"error": getattr(exc, "detail", str(exc))})
        except Exception:
            queue.put_nowait({"error": "智能体执行中断"})
        finally:
            queue.put_nowait(None)

    worker = asyncio.create_task(produce())
    workers.add(worker)
    worker.add_done_callback(workers.discard)
    try:
        while (event := await queue.get()) is not None:
            yield json.dumps(event, ensure_ascii=False) + "\n"
    finally:
        if worker.done():
            await worker


@app.post("/api/chat/stream")
async def monitored_chat(request: ChatRequest):
    return StreamingResponse(stream_chat(request), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=6888)
