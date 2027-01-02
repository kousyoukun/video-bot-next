import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.core.keys import Keys  # noqa: E402
from vdl.core.models import TaskRecord, TaskStatus  # noqa: E402
from vdl.core.task_store import TaskStore  # noqa: E402
from vdl.leader.notifier import NotifierRouter  # noqa: E402
from vdl.leader.progress import ProgressReporter  # noqa: E402


class FakeNotifier:
    def __init__(self):
        self.sent = []
        self.edited = []

    async def send(self, chat_id, text, actions=None):
        self.sent.append((chat_id, text, actions))
        return "mid-1"

    async def edit(self, chat_id, message_id, text, actions=None):
        self.edited.append((chat_id, message_id, text, actions))


class FakeRedis:
    def __init__(self):
        self.zrev = []

    async def zrevrange(self, key, start, end):
        return list(self.zrev)


class FakeStore:
    def __init__(self, tasks=None):
        self.tasks = tasks or {}

    async def get_task(self, task_id):
        return self.tasks.get(task_id)


class TaskSourceTest(unittest.TestCase):
    def test_task_record_default_source(self):
        task = TaskRecord.from_hash("t1", {})
        self.assertEqual(task.source, "telegram")

    def test_task_record_reads_source(self):
        task = TaskRecord.from_hash("t1", {"source": "feishu"})
        self.assertEqual(task.source, "feishu")

    def test_create_batch_and_items_propagate_source(self):
        redis = FakeRedisPipeline()
        store = TaskStore(redis, Keys("vdl:"))
        batch_id = self._run(
            store.create_batch(
                url="https://example.com/v",
                platform="example.com",
                chat_id="ou_admin",
                message_id="",
                channel_id="-1001",
                user_id="ou_admin",
                source="feishu",
            )
        )
        self.assertEqual(redis.hashes["vdl:task:%s" % batch_id]["source"], "feishu")

        parent = TaskRecord(id=batch_id, source="feishu", platform="example.com")
        child_ids = self._run(
            store.create_items(parent, [{"url": "https://example.com/v"}])
        )
        self.assertEqual(
            redis.hashes["vdl:task:%s" % child_ids[0]]["source"], "feishu"
        )

    @staticmethod
    def _run(coro):
        import asyncio

        return asyncio.run(coro)


class FakeRedisPipeline:
    def __init__(self):
        self.hashes = {}
        self._pipe = None

    def pipeline(self):
        self._pipe = FakePipeline(self)
        return self._pipe

    def hset(self, key, mapping=None, **kwargs):
        self.hashes.setdefault(key, {}).update(mapping or {})

    def sadd(self, *args):
        return None

    def xadd(self, *args):
        return None

    def hincrby(self, *args):
        return None


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis

    def hset(self, key, mapping=None, **kwargs):
        self.redis.hashes.setdefault(key, {}).update(mapping or {})
        return self

    def sadd(self, *args):
        return self

    def xadd(self, *args):
        return self

    async def execute(self):
        return []


class NotifierRouterTest(unittest.IsolatedAsyncioTestCase):
    async def test_routes_by_source(self):
        router = NotifierRouter()
        telegram = FakeNotifier()
        feishu = FakeNotifier()
        router.register("telegram", telegram)
        router.register("feishu", feishu)

        msg_id = await router.send("feishu", "ou_admin", "hello")
        self.assertEqual(msg_id, "mid-1")
        await router.edit("telegram", "123", "456", "world")
        self.assertEqual(feishu.sent, [("ou_admin", "hello", None)])
        self.assertEqual(telegram.edited, [("123", "456", "world", None)])

    async def test_missing_source_is_noop(self):
        router = NotifierRouter()
        self.assertIsNone(await router.send("feishu", "ou_admin", "hello"))
        await router.edit("feishu", "ou_admin", "om_1", "hello")


class ProgressRoutingTest(unittest.IsolatedAsyncioTestCase):
    def make_reporter(self, tasks=None):
        router = NotifierRouter()
        telegram = FakeNotifier()
        feishu = FakeNotifier()
        router.register("telegram", telegram)
        router.register("feishu", feishu)
        redis = FakeRedis()
        reporter = ProgressReporter(
            redis=redis,
            keys=Keys("vdl:"),
            store=FakeStore(tasks),
            notifier=router,
        )
        return reporter, redis, telegram, feishu

    async def test_feishu_progress_edit_carries_cancel_action(self):
        reporter, _, telegram, feishu = self.make_reporter()
        task = TaskRecord(
            id="t1",
            source="feishu",
            chat_id="ou_admin",
            message_id="om_1",
            status=TaskStatus.RUNNING.value,
            worker_id="node-a",
        )
        await reporter._maybe_edit(task, "[t1] 下载中 10%")
        self.assertEqual(len(feishu.edited), 1)
        chat_id, message_id, text, actions = feishu.edited[0]
        self.assertEqual((chat_id, message_id), ("ou_admin", "om_1"))
        self.assertEqual(text, "[t1] 下载中 10%")
        self.assertEqual(actions, [{"action": "cancel", "task_id": "t1"}])
        self.assertEqual(telegram.edited, [])

    async def test_terminal_edit_has_no_actions(self):
        reporter, _, _, feishu = self.make_reporter()
        task = TaskRecord(
            id="t1",
            source="feishu",
            chat_id="ou_admin",
            message_id="om_1",
            status=TaskStatus.COMPLETED.value,
        )
        await reporter._maybe_edit(task, "[t1] 已完成")
        self.assertIsNone(feishu.edited[0][3])

    async def test_telegram_source_uses_telegram_notifier(self):
        reporter, _, telegram, feishu = self.make_reporter()
        task = TaskRecord(
            id="t1",
            chat_id="-100123",
            message_id="42",
            status=TaskStatus.RUNNING.value,
        )
        await reporter._maybe_edit(task, "[t1] 下载中")
        self.assertEqual(len(telegram.edited), 1)
        self.assertEqual(telegram.edited[0][:2], ("-100123", "42"))
        self.assertEqual(feishu.edited, [])

    async def test_terminal_failed_task_without_message_uses_router_send(self):
        task = TaskRecord(
            id="t2",
            source="feishu",
            chat_id="ou_admin",
            status=TaskStatus.FAILED.value,
            error="boom",
            finished_at=str(int(time.time())),
        )
        reporter, redis, telegram, feishu = self.make_reporter({"t2": task})
        redis.zrev = [b"t2"]
        await reporter._notify_terminal_tasks([])
        self.assertEqual(len(feishu.sent), 1)
        self.assertEqual(feishu.sent[0][0], "ou_admin")
        self.assertIn("[t2] 失败", feishu.sent[0][1])
        self.assertEqual(telegram.sent, [])


if __name__ == "__main__":
    unittest.main()
