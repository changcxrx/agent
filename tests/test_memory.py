import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from my_agent.agent.manus import Manus
from my_agent.memory.long_term import store
from my_agent.web import app


class FakeModel:
    def __init__(self):
        self.messages = []
    def bind_tools(self, tools):
        return self
    async def ainvoke(self, messages):
        self.messages.append(list(messages))
        return AIMessage(content="好的")


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        directory = Path(self.tmp.name)
        self.files = patch.multiple(store, MEMORY_FILE=directory / "memory.md", LOCK_FILE=directory / "memory.lock")
        self.files.start()

    def tearDown(self):
        self.files.stop()
        self.tmp.cleanup()

    async def test_injected_each_model_call(self):
        store.append_memory("喜欢中文")
        model = FakeModel()
        agent = Manus(model)
        await agent.run("你好")
        self.assertIn("喜欢中文", model.messages[0][0].content)
        store.append_memory("喜欢 Python")
        await agent.run("继续")
        self.assertIn("喜欢 Python", model.messages[1][0].content)

    async def test_api_limits_and_conflict(self):
        with TestClient(app) as client:
            initial = client.get('/api/memory').json()
            response = client.put('/api/memory', json={'content': '记忆😀', 'version': initial['version']})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(client.get('/api/memory').json()['content'], '记忆😀')
            self.assertEqual(client.put('/api/memory', json={'content':'旧数据', 'version':initial['version']}).status_code, 409)
            version = response.json()['version']
            self.assertEqual(client.put('/api/memory', json={'content':'字' * (store.MAX_CHARS + 1), 'version':version}).status_code, 422)
            store.save_memory('字' * store.MAX_CHARS, version)
            with self.assertRaisesRegex(ValueError, '手动删除'):
                store.append_memory('超出')
            self.assertEqual(len(store.read_memory()['content']), store.MAX_CHARS)

if __name__ == '__main__':
    unittest.main()
