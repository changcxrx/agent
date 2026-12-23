import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, ToolMessage
from my_agent.context.budget import TokenBudget
from my_agent.context.manager import ContextManager
from my_agent.context.pruning import prune
from my_agent.memory.short_term import store


def batch(*names):
    calls = [dict(name=name, args={"i": i}, id=str(i)) for i, name in enumerate(names)]
    return [AIMessage(content="", tool_calls=calls)] + [
        ToolMessage(content="原文", tool_call_id=c["id"]) for c in calls]


class PruningTest(unittest.IsolatedAsyncioTestCase):
    def test_budget(self):
        self.assertEqual(TokenBudget(8192, 1024, 128).trigger, 7040)
        self.assertEqual(TokenBudget(8192, 200, 128).trigger, 7373)
        self.assertEqual(TokenBudget.external_limit(16000), 2400)

    def test_duplicates_and_errors(self):
        a, b = batch("query"), batch("query")
        a[0].tool_calls[0]["args"] = {"a":2,"b":3}
        b[0].tool_calls[0]["args"] = {"b":3,"a":2}
        b[1].content = "更新"
        failure = batch("other")
        failure[1].status = "error"
        result = prune(a+b+failure)
        self.assertEqual([m.content for m in result[1::2]], ["[cleared]", "更新", "[cleared]"])
        self.assertEqual(result[-1].status, "error")
        self.assertEqual(result[-1].tool_call_id, "0")
        self.assertEqual(a[1].content, "原文")

    def test_micro(self):
        old = batch("task", "todo", "query", "pinned")
        tail = batch("a","b","c","d")+batch("e")
        result = prune(old+tail, micro=True, protected={"task","todo","pinned"})
        self.assertEqual([i for i,m in enumerate(result) if m.content=="[cleared]"], [3])
        result = prune(batch("a","b","c")+batch("d")+batch("e"), micro=True)
        self.assertEqual([i for i,m in enumerate(result) if m.content=="[cleared]"], [1,2])

    async def test_threshold_and_archive(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store,"ROOT",Path(tmp)))
        log = self.enterContext(store.session(store.create()))
        ctx = ContextManager("系统私有规则", include_memory=False)
        ctx.journal = log
        ctx.start("原任务")
        for msg in batch("query")+batch("query")+batch("x","y","z")+batch("w"):
            ctx.record(msg)
        before = log.file.read_bytes()
        ctx.raw_model = AsyncMock()
        ctx.raw_model.ainvoke.return_value = AIMessage(content="独立摘要")
        with patch("my_agent.context.manager.window",return_value=8192), patch(
            "my_agent.context.manager.estimate", side_effect=[7039,7040,6900,8000,7600,7300,500]):
            self.assertNotIn("[cleared]",[m.content for m in await ctx.prepare()])
            self.assertIn("[cleared]",[m.content for m in await ctx.prepare()])
            ctx.raw_model.ainvoke.assert_not_called()
            result = await ctx.prepare()
        self.assertTrue(log.rotated)
        self.assertIn("原任务",result[1].content)
        self.assertNotIn("系统私有规则",str(ctx.raw_model.ainvoke.call_args))
        self.assertEqual(store.segments(log.path)[0].read_bytes(),before)
        self.assertEqual(next(store.rows(log.file))["role"],"summary")

    async def test_micro_avoids_rotation(self):
        ctx = ContextManager("rules", include_memory=False)
        ctx.start("request")
        for msg in batch("old")+batch("a", "b")+batch("c"):
            ctx.record(msg)
        with patch("my_agent.context.manager.estimate", side_effect=[8100, 500]):
            projected = await ctx.prepare()
        self.assertEqual(projected[3].content, "[cleared]")
        self.assertEqual(ctx.messages[3].content, "原文")
        self.assertEqual(ctx.budget_report["micro"], 500)

    def test_read_page_fits(self):
        from my_agent.tools import results
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(results,"RESULT_DIR",Path(tmp)))
        self.enterContext(patch.object(results,"window",return_value=1024))
        results.context_content("测试内容"*1000, "one", "session")
        file = next(Path(tmp).glob("*.md"))
        page = results.make_reader(lambda:"session").invoke({"path":str(file)})
        self.assertIn("offset=",page)
        self.assertEqual(results.context_content(page,"two","session"),page)

    async def test_report_compression(self):
        import asyncio
        from my_agent.monitor import events
        queue = asyncio.Queue()
        token = events.set(queue)
        self.addCleanup(events.reset, token)
        self.enterContext(patch.dict("os.environ", MODEL_CONTEXT_TOKENS="8192",
                                     OUTPUT_RESERVE_TOKENS="1024", SAFETY_MARGIN_TOKENS="128"))
        ctx = ContextManager("系统", include_memory=False)
        ctx.start("任务")
        ctx.raw_model = AsyncMock()
        ctx.raw_model.ainvoke.return_value = AIMessage(content="概要")
        ctx.messages.insert(1, AIMessage(content=" long"*7600))
        for name in ["a","a","error","old","recent1","recent2","recent3"]:
            call, result = batch(name)
            result.content = " test"*100
            if name == "error":
                result.status = "error"
            ctx.record(call)
            ctx.record(result)
        await ctx.prepare()
        data = [queue.get_nowait() for _ in range(queue.qsize())]
        self.assertTrue(data[:-1])
        for event in data[:-1]:
            self.assertEqual(event["mode"], "summary")
        for event in data:
            self.assertEqual(sum(event["parts"].values()),event["total"])
        r = data[-1]["report"]
        sizes = [r[k] for k in ("initial","duplicates","duplicates_and_errors","micro","summary")]
        self.assertTrue(all(a>b for a,b in zip(sizes,sizes[1:])))
        self.assertEqual(data[-1]["total"],sizes[-1])
        self.assertIn("当前任务",data[-1]["parts"])
