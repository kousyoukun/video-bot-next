import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.config import Settings  # noqa: E402
from vdl.core.cookies import (  # noqa: E402
    cookie_invalid_message,
    cookie_missing_message,
    is_cookie_error,
)
from vdl.core.cookies import CookieStore  # noqa: E402
from vdl.core.keys import Keys  # noqa: E402
from vdl.core.models import (  # noqa: E402
    ErrorCode,
    TaskKind,
    TaskRecord,
    TaskStatus,
)
from vdl.leader.dispatcher import Dispatcher  # noqa: E402
from vdl.leader.notifier import NotifierRouter, TelegramNotifier  # noqa: E402
from vdl.leader.progress import ProgressReporter, format_task_text  # noqa: E402
from vdl.worker.consumer import WorkerConsumer  # noqa: E402
from vdl.worker.downloader import classify_download_error  # noqa: E402


class FakeStore:
    def __init__(self, tasks=None):
        self.failed = []
        self.requeued = []
        self.stats = []
        self.tasks = tasks or {}

    async def fail(self, task_id, error, worker_id=""):
        self.failed.append((task_id, error, worker_id))
        return True

    async def bump_stats(self, field):
        self.stats.append(field)

    async def requeue(self, task_id, worker_id, error, status="queued"):
        self.requeued.append((task_id, error, status))
        return True

    async def active_ids(self):
        return []

    async def get_tasks(self, task_ids):
        return []

    async def get_task(self, task_id):
        return self.tasks.get(task_id)

    async def batch_children(self, batch_id):
        return []


class FakeCookieStore:
    def __init__(self, configured):
        self.configured = configured

    async def status(self, platform):
        return {"platform": platform, "configured": self.configured}


class FakeRedis:
    def __init__(self, recent_ids):
        self.recent_ids = recent_ids

    async def zrevrange(self, key, start, end):
        return list(self.recent_ids)


class FakeBotClient:
    def __init__(self):
        self.edits = []
        self.sent = []

    async def edit_message(self, chat, message_id, text):
        self.edits.append((chat, message_id, text))

    async def send_message(self, chat, text):
        self.sent.append((chat, text))


class CookieErrorClassificationTest(unittest.TestCase):
    def test_x_unavailable_markers_classified_as_cookie_invalid(self):
        cases = [
            "ERROR: [twitter] 2130633022848557568: Video #1 is unavailable",
            "ERROR: [twitter] 123: No video could be found in this tweet",
            "ERROR: [twitter] 123: This tweet is unavailable",
        ]
        for message in cases:
            self.assertEqual(
                classify_download_error(Exception(message)),
                ErrorCode.COOKIE_INVALID.value,
                message,
            )

    def test_cookie_messages_include_setup_instructions(self):
        missing = cookie_missing_message("x")
        self.assertIn("未配置 X Cookies", missing)
        self.assertIn("/cookies set x", missing)
        self.assertIn("/cookies test x", missing)
        invalid = cookie_invalid_message("x")
        self.assertIn("已失效或无效", invalid)
        self.assertIn("/cookies set x", invalid)
        self.assertTrue(is_cookie_error("cookie_missing: " + missing))
        self.assertTrue(is_cookie_error("cookie_invalid: " + invalid))
        self.assertFalse(is_cookie_error("unknown: something else"))


class ConsumerCookieFailureTest(unittest.TestCase):
    def _consumer(self, configured):
        consumer = WorkerConsumer.__new__(WorkerConsumer)
        consumer.store = FakeStore()
        consumer.cookie_store = FakeCookieStore(configured)
        consumer.node_id = "node-a"
        return consumer

    def test_missing_cookies_notifies_and_does_not_retry(self):
        consumer = self._consumer(False)
        task = TaskRecord(
            id="t1",
            platform="x",
            kind=TaskKind.BATCH.value,
            attempts=1,
            max_attempts=3,
        )
        asyncio.run(
            consumer._handle_failure(
                task,
                "ERROR: [twitter] 123: Video #1 is unavailable",
                ErrorCode.COOKIE_INVALID.value,
            )
        )
        self.assertEqual(consumer.store.requeued, [])
        self.assertEqual(len(consumer.store.failed), 1)
        error = consumer.store.failed[0][1]
        self.assertTrue(error.startswith("cookie_missing:"))
        self.assertIn("/cookies set x", error)

    def test_invalid_cookies_notifies_and_does_not_retry(self):
        consumer = self._consumer(True)
        task = TaskRecord(
            id="t2",
            platform="youtube",
            kind=TaskKind.ITEM.value,
            attempts=1,
            max_attempts=3,
        )
        asyncio.run(
            consumer._handle_failure(
                task,
                "Sign in to confirm you're not a bot",
                ErrorCode.COOKIE_INVALID.value,
            )
        )
        self.assertEqual(consumer.store.requeued, [])
        error = consumer.store.failed[0][1]
        self.assertTrue(error.startswith("cookie_invalid:"))
        self.assertIn("已失效或无效", error)
        self.assertIn("/cookies set youtube", error)

    def test_failed_task_text_contains_cookie_guidance(self):
        task = TaskRecord(
            id="t3",
            status=TaskStatus.FAILED.value,
            error="cookie_missing: " + cookie_missing_message("x"),
        )
        text = format_task_text(task, {})
        self.assertIn("失败", text)
        self.assertIn("未配置 X Cookies", text)
        self.assertIn("/cookies set x", text)


class DispatcherCookieHintTest(unittest.TestCase):
    def _dispatcher(self, configured=False):
        class SubmitStore:
            async def find_active_by_url(self, url):
                return None

            async def create_batch(self, **kwargs):
                return "t1"

            async def bump_stats(self, field):
                pass

        class SettingsStore:
            async def get_quality(self):
                return "max"

        return Dispatcher(
            redis=None,
            keys=Keys("vdl:"),
            store=SubmitStore(),
            settings_store=SettingsStore(),
            cookie_store=FakeCookieStore(configured),
            config=Settings(),
        )

    def test_submit_without_cookies_includes_setup_hint(self):
        dispatcher = self._dispatcher(False)
        result = asyncio.run(
            dispatcher.submit(
                url="https://x.com/user/status/123/video/1",
                chat_id="100",
                message_id="",
                user_id="100",
            )
        )
        self.assertTrue(result.ok)
        self.assertIn("未配置 X Cookies", result.message)
        self.assertIn("/cookies set x", result.message)

    def test_submit_third_party_platform_has_no_cookie_hint(self):
        dispatcher = self._dispatcher(False)
        result = asyncio.run(
            dispatcher.submit(
                url="https://vimeo.com/123",
                chat_id="100",
                message_id="",
                user_id="100",
            )
        )
        self.assertTrue(result.ok)
        self.assertNotIn("Cookies", result.message)


class ThirdPartyCookieSupportTest(unittest.TestCase):
    def test_missing_probe_url_for_third_party(self):
        from vdl.worker.downloader import test_cookies

        ok, message = test_cookies("bilibili.com")
        self.assertFalse(ok)
        self.assertIn("/cookies test bilibili.com", message)

    def test_cookie_store_status_all_lists_configured_platforms(self):
        class ScanRedis:
            async def scan_iter(self, match):
                yield b"vdl:cookies:youtube"
                yield b"vdl:cookies:bilibili.com"

            async def hgetall(self, key):
                if key == "vdl:cookies:bilibili.com":
                    return {b"version": b"2", b"size": b"10"}
                return {}

        store = CookieStore(ScanRedis(), Keys("vdl:"), 1024)
        statuses = asyncio.run(store.status_all())
        self.assertEqual(list(statuses.keys()), ["youtube", "x", "bilibili.com"])
        self.assertTrue(statuses["bilibili.com"]["configured"])
        self.assertEqual(statuses["bilibili.com"]["version"], 2)


class ProgressCookieNotificationTest(unittest.TestCase):
    def test_failed_cookie_task_edits_progress_message(self):
        task = TaskRecord(
            id="t4",
            kind=TaskKind.BATCH.value,
            status=TaskStatus.FAILED.value,
            platform="x",
            chat_id="100",
            message_id="42",
            error="cookie_missing: " + cookie_missing_message("x"),
            finished_at=str(int(time.time())),
        )
        store = FakeStore({"t4": task})
        redis = FakeRedis(["t4"])
        bot = FakeBotClient()

        async def run():
            router = NotifierRouter()
            router.register("telegram", TelegramNotifier(bot))
            reporter = ProgressReporter(redis, Keys("vdl:"), store, router)
            await reporter._tick()

        asyncio.run(run())
        self.assertEqual(len(bot.edits), 1)
        chat, message_id, text = bot.edits[0]
        self.assertEqual((chat, message_id), (100, 42))
        self.assertIn("未配置 X Cookies", text)
        self.assertIn("/cookies set x", text)


if __name__ == "__main__":
    unittest.main()
