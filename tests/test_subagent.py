import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

from my_agent.agent.manus import Manus
from my_agent.memory.short_term import store


class ScriptedModel:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def bind_tools(self, schemas):
        names = {item["function"]["name"] for item in schemas}

        async def invoke(messages):
            self.calls.append((names, messages))
            return next(self.replies)

        # 网页主智能体走流式；把整条回复包装成单分块。
        def stream(messages):
            async def gen():
                reply = await invoke(messages)
                yield AIMessageChunk(**reply.model_dump(exclude={"type", "chunks"}))
            return gen()

        from types import SimpleNamespace
        return SimpleNamespace(ainvoke=invoke, astream=stream)


def call(name, **args):
    return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=name + "-1")])


class SubAgentTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "ROOT", Path(tmp)))
        self.enterContext(patch("my_agent.context.manager.read_memory",
                                return_value={"content": "主会话长期偏好"}))
        self.enterContext(patch("my_agent.context.manager.window", return_value=16000))
        self.uid = store.create()

    async def run_parent(self, model, request):
        with store.session(self.uid) as log:
            agent = Manus(model)
            agent.journal = log
            return await agent.run(request)

    async def test_delegate_then_resume_from_new_parent_instance(self):
        model = ScriptedModel([call("task", prompt="计算12加23"), call("add", a=12, b=23),
                               AIMessage(content="合计35"), AIMessage(content="已汇总")])
        await self.run_parent(model, "主会话私有背景")
        names, messages = model.calls[1]
        self.assertFalse({"remember", "task"} & names)
        self.assertEqual(len(messages), 2)
        self.assertNotIn("主会话长期偏好", messages[0].content)
        self.assertEqual(messages[1].content, "计算12加23")
        parent_messages = model.calls[-1][1]
        self.assertEqual(len([m for m in parent_messages if isinstance(m, ToolMessage)]), 1)
        response = json.loads(parent_messages[-1].content)
        self.assertEqual(response["result"], "合计35")
        uid = response["agent_id"]
        folder = store.ROOT / self.uid / "subagents" / uid
        self.assertEqual(len(store.listing()), 1)
        original = store.segments(folder)[0].read_bytes()
        with store.session(self.uid) as log:
            log.rotate("主会话已经压缩")
        resumed = ScriptedModel([call("task", prompt="复查刚才的数据", agent_id=uid),
                                 AIMessage(content="核对无误"), AIMessage(content="完成")])
        await self.run_parent(resumed, "继续")
        previous = resumed.calls[1][1]
        self.assertEqual([m.content for m in previous[1:]],
                         ["计算12加23", "", "35.0", "合计35", "复查刚才的数据"])
        self.assertEqual(json.loads(resumed.calls[-1][1][-1].content)["agent_id"], uid)
        self.assertTrue(store.segments(folder)[0].read_bytes().startswith(original))

    async def test_selective_and_resume(self):
        model = ScriptedModel([AIMessage(content="收到"), AIMessage(content="复查完毕")])
        with store.session(self.uid) as log:
            agent = Manus(model)
            agent.journal = log
            agent.context.start("新任务", [{"role":"user","content":"无关记录"},
                                        {"role":"user","content":"端口6888"}])
            await agent.context.prepare()
            task = agent.tools["task"]
            args = dict(prompt="核对配置", context_mode="selective", user_turns=[2],
                        context_summary="使用WSL")
            data = json.loads(await task.ainvoke(args))
            sent = model.calls[0][1]
            self.assertIn("端口6888", sent[1].text)
            self.assertIn("使用WSL", sent[1].text)
            for hidden in ("主会话长期偏好","无关记录","新任务"):
                self.assertNotIn(hidden, str(sent))
            uid = data["agent_id"]
            with self.assertRaises(ValueError):
                await task.ainvoke(dict(prompt="切换", agent_id=uid, context_mode="fork"))
            agent.context.start("另一个主任务")
            await agent.context.prepare()
            resumed = json.loads(await task.ainvoke(dict(agent_id=uid, prompt="复查")))
            self.assertEqual(resumed["context_mode"], "selective")
            self.assertEqual(str(model.calls[1][1]).count("端口6888"), 1)
            self.assertNotIn("另一个主任务", str(model.calls[1][1]))

    async def test_fork_input_and_boundaries(self):
        model = ScriptedModel([call("add", a=12,b=23),
                               call("task",prompt="核实分支",context_mode="fork"),
                               AIMessage(content="确认"),AIMessage(content="汇总")])
        await self.run_parent(model, "核对历史")
        names, child = model.calls[2]
        self.assertFalse({"task","remember","todo"} & names)
        self.assertIn("主会话长期偏好", child[1].text)
        self.assertEqual([m.type for m in child], ["system","human","human","ai","tool","human"])
        self.assertEqual(child[2].text, "核对历史")
        self.assertEqual(child[3].tool_calls[0]["id"], child[4].tool_call_id)
        self.assertEqual(child[4].content, "35.0")
        self.assertEqual(child[-1].text, "核实分支")
        self.assertNotIn("核实分支", [m.text for m in model.calls[-1][1] if m.type=="human"])

    async def test_modes_in_one_batch(self):
        from my_agent.web import app, ChatRequest, stream_chat, transcript
        from unittest.mock import AsyncMock
        from uuid import UUID
        import asyncio
        self.enterContext(patch("my_agent.web.load_mcp_tools", AsyncMock(return_value=[])))
        self.enterContext(patch.object(app.state, "task_slots", asyncio.Semaphore(3), create=True))
        modes = ["isolated","selective","fork"]
        calls = [dict(name="task",id=m,args=dict(prompt=m,context_mode=m,
                  context_summary="只选这句" if m=="selective" else "")) for m in modes]
        model = ScriptedModel([AIMessage(content="",tool_calls=calls)] +
                              [AIMessage(content="好") for _ in range(4)])
        self.enterContext(patch("my_agent.web.create_chat_model",return_value=model))
        req = ChatRequest(session_id=self.uid,message="主会话原文")
        events = [json.loads(line) async for line in stream_chat(req)]
        self.assertEqual(events[-1]["result"]["reply"],"好")
        snapshots = {msgs[-1].text:msgs for names,msgs in model.calls if "task" not in names}
        self.assertEqual(len(snapshots["isolated"]),2)
        self.assertIn("只选这句",str(snapshots["selective"]))
        self.assertNotIn("主会话原文",str(snapshots["selective"]))
        self.assertIn("主会话原文",str(snapshots["fork"]))
        self.assertNotIn("只选这句",str(snapshots["fork"]))
        runs = transcript(UUID(self.uid))[0]["monitor"][1:]
        self.assertEqual({r["context_mode"] for r in runs},set(modes))
        for r in runs:
            self.assertEqual(r["inherited_tokens"] == 0, r["context_mode"]=="isolated")
            self.assertTrue(all(e["context_mode"]==r["context_mode"] for e in events
                                if e.get("run")==r["run"] and "state" in e))

    async def test_invalid_inheritance(self):
        model = ScriptedModel([])
        with store.session(self.uid) as log:
            agent = Manus(model)
            agent.journal = log
            task = agent.tools["task"]
            for args in (dict(context_mode="selective"), dict(context_mode="isolated",user_turns=[1]),
                         dict(context_mode="selective",user_turns=[999]), dict(context_mode="fork"),
                         dict(context_mode="selective",context_summary=" x"*20000)):
                with self.assertRaises(ValueError):
                    await task.ainvoke(dict(prompt="测试",**args))
            self.assertEqual(await task.ainvoke({}),"[]")
            self.assertFalse(model.calls)

    async def test_lookup_and_isolation(self):
        model = ScriptedModel([AIMessage(content="结果")])
        agent = Manus(model)
        with store.session(self.uid) as log:
            agent.journal = log
            task = agent.tools["task"]
            uid = json.loads(await task.ainvoke({"prompt":"调研"}))["agent_id"]
            self.assertEqual(json.loads(await task.ainvoke({}))[0]["id"], uid)
        with store.session(store.create()) as log:
            agent.journal = log
            self.assertEqual(json.loads(await task.ainvoke({})), [])
            for invalid in (uid, "../other"):
                with self.assertRaises(ValueError):
                    await task.ainvoke({"prompt":"追问", "agent_id":invalid})

    async def test_parallel_tasks_join_in_order_and_isolate_errors(self):
        import asyncio

        active = 0
        peak = 0
        saturated = asyncio.Event()
        release = asyncio.Event()
        slots = asyncio.Semaphore(3)

        async def work(child, prompt):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 3:
                saturated.set()
            try:
                await release.wait()
                if prompt == "1":
                    raise RuntimeError("模拟失败")
                if prompt == "0":
                    await asyncio.sleep(0.01)
                return prompt
            finally:
                active -= 1

        calls = [dict(name="task", args={"prompt": str(i)}, id=str(i)) for i in range(5)]
        models = [ScriptedModel([AIMessage(content="", tool_calls=group), AIMessage(content="汇总")])
                  for group in (calls[:2], calls[2:])]

        async def run(uid, model):
            with store.session(uid) as log:
                agent = Manus(model, task_slots=slots)
                agent.journal = log
                return await agent.run("并行调研")

        with patch("my_agent.tools.task.GeneralSubAgent.run", work):
            jobs = asyncio.gather(run(self.uid, models[0]), run(store.create(), models[1]))
            try:
                await asyncio.wait_for(saturated.wait(), timeout=3)
                await asyncio.sleep(0)
                self.assertEqual([len(m.calls) for m in models], [1, 1])
            finally:
                release.set()
                await asyncio.wait_for(jobs, timeout=5)
        self.assertEqual(peak, 3)
        results = [msg for model in models for msg in model.calls[1][1] if isinstance(msg, ToolMessage)]
        self.assertEqual([m.tool_call_id for m in results], list("01234"))
        self.assertEqual(results[1].status, "error")
        self.assertEqual([json.loads(m.content)["result"] for m in results if m.status == "success"],
                         ["0", "2", "3", "4"])

    async def test_same_child_resumes_sequentially(self):
        model = ScriptedModel([AIMessage(content="初始")])
        with store.session(self.uid) as log:
            agent = Manus(model)
            agent.journal = log
            uid = json.loads(await agent.tools["task"].ainvoke({"prompt":"初始"}))["agent_id"]
        calls = [dict(name="task", args={"prompt": prompt, "agent_id":uid}, id=prompt)
                 for prompt in ("追问一", "追问二")]
        resumed = ScriptedModel([AIMessage(content="", tool_calls=calls), AIMessage(content="答一"),
                                 AIMessage(content="答二"), AIMessage(content="汇总")])
        self.assertEqual(await self.run_parent(resumed, "继续"), "汇总")
        self.assertEqual(resumed.calls[2][1][-2].content, "答一")


class MonitorTest(unittest.IsolatedAsyncioTestCase):
    async def test_stream(self):
        from my_agent.web import app, ChatRequest, stream_chat
        import asyncio
        from unittest.mock import AsyncMock
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "ROOT", Path(tmp)))
        self.enterContext(patch("my_agent.context.manager.window", return_value=16000))
        self.enterContext(patch("my_agent.context.manager.read_memory", return_value={"content":""}))
        self.enterContext(patch("my_agent.web.load_mcp_tools", AsyncMock(return_value=[])))
        self.enterContext(patch.object(app.state, "task_slots", asyncio.Semaphore(1), create=True))
        usage = dict(input_tokens=120, output_tokens=10, total_tokens=130)
        task = AIMessage(content="", tool_calls=[
            dict(name="task", args={"prompt":name}, id=name) for name in ("one","two")])
        model = ScriptedModel([task, call("add", a=1,b=2).model_copy(update={"usage_metadata":usage}),
                               AIMessage(content="3", usage_metadata=usage),
                               AIMessage(content="ok"), AIMessage(content="final")])
        self.enterContext(patch("my_agent.web.create_chat_model", return_value=model))
        events = [json.loads(line) async for line in stream_chat(ChatRequest(session_id=store.create(), message="start"))]
        self.assertEqual(events.pop(), {"result":{"reply":"final","compressed":False}})
        contexts = [e for e in events if e.get("kind") == "context"]
        self.assertEqual(len(contexts), 5)
        self.assertEqual(sum(bool(e["agent_id"]) for e in contexts), 3)
        self.assertTrue(all(sum(e["parts"].values()) == e["total"] for e in contexts))
        events = [e for e in events if e.get("kind") not in ("context", "token")]
        one, two = ([e for e in events if e["prompt"] == name] for name in ("one","two"))
        self.assertEqual(two[0]["state"], "排队中")
        self.assertLessEqual(two[0]["at"], one[-1]["at"])
        self.assertGreaterEqual(two[1]["at"], one[-1]["at"])
        self.assertTrue(any(e["state"] == "调用工具" for e in one))
        self.assertEqual(one[-1]["tools"], [dict(name="add",step=1,status="成功")])
        self.assertEqual(one[-1]["step"], 2)
        self.assertEqual(one[-1]["inputs"], 240)
        self.assertEqual(one[-1]["outputs"], 20)
        self.assertFalse(one[-1]["estimated"])
        self.assertTrue(two[-1]["estimated"])
        self.assertNotEqual(one[-1]["agent_id"], two[-1]["agent_id"])
        from my_agent.web import transcript
        from uuid import UUID
        uid = UUID(store.listing()[0]["id"])
        with store.session(uid) as log:
            self.assertNotIn("turn_id", log.load()[0].model_extra)
            log.rotate("压缩后的摘要")
        again = ScriptedModel([call("task", prompt="resume", agent_id=one[-1]["agent_id"]),
                               AIMessage(content="done"), AIMessage(content="final")])
        with patch("my_agent.web.create_chat_model", return_value=again):
            from my_agent.web import chat
            await chat(ChatRequest(session_id=uid, message="start"))
        items = transcript(uid)
        self.assertEqual(items[0]["contexts"], contexts)
        # 主智能体现在也有运行事件，排在子智能体之前。
        self.assertIsNone(items[0]["monitor"][0]["agent_id"])
        self.assertEqual(items[0]["monitor"][1:], [one[-1], two[-1]])
        resumed = next(m for m in items[2]["monitor"] if m["agent_id"])
        self.assertEqual(resumed["agent_id"], one[-1]["agent_id"])
        self.assertNotEqual(resumed["run"], one[-1]["run"])
        self.assertEqual(len(items[2]["monitor"]), 2)
        self.assertEqual(transcript(UUID(store.create())), [])
        path = store.ROOT / str(uid) / "monitor" / (items[2]["turn_id"] + ".jsonl")
        with path.open("a") as out:
            out.write(json.dumps(dict(resumed, done=False)) + "\n{")
        interrupted = next(m for m in transcript(uid)[2]["monitor"] if m["agent_id"])
        self.assertEqual(interrupted["state"], "执行中断")
