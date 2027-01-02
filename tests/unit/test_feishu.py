import asyncio
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.config import Settings, load_settings  # noqa: E402
from vdl.core.models import TaskKind, TaskRecord, TaskStatus  # noqa: E402
from vdl.leader.dispatcher import SubmitResult  # noqa: E402
from vdl.leader.feishu.bot import FeishuBot  # noqa: E402
from vdl.leader.feishu.cards import CARD_MAX_TEXT, build_card  # noqa: E402
from vdl.leader.feishu.handlers import FEISHU_HELP_TEXT, FeishuHandlers  # noqa: E402


class FakeRouter:
    def __init__(self):
        self.sent = []
        self.next_id = "om_1"

    async def send(self, source, chat_id, text, actions=None):
        self.sent.append(
            {"source": source, "chat_id": chat_id, "text": text, "actions": actions}
        )
        return self.next_id

    async def edit(self, source, chat_id, message_id, text, actions=None):
        return None


class FakeDispatcher:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    async def submit(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


class FakeStore:
    def __init__(self):
        self.fields = {}
        self.tasks = {}
        self.children = {}
        self.cancelled = []
        self.queue = []

    async def set_fields(self, task_id, **fields):
        self.fields[task_id] = fields

    async def get_task(self, task_id):
        return self.tasks.get(task_id)

    async def batch_children(self, batch_id):
        return self.children.get(batch_id, [])

    async def get_tasks(self, task_ids):
        return [self.tasks[tid] for tid in task_ids if tid in self.tasks]

    async def request_cancel(self, task_id):
        self.cancelled.append(task_id)
        return self.tasks.get(task_id)

    async def list_queue(self):
        return self.queue


class FakeHistory:
    async def list_page(self, page):
        return [], 0


class FakeElector:
    term = 7


def make_handlers(dispatcher_result=None, dispatcher_error=None):
    config = Settings(feishu={"enabled": True, "admin_open_id": "ou_admin"})
    router = FakeRouter()
    dispatcher = FakeDispatcher(dispatcher_result, dispatcher_error)
    store = FakeStore()
    handlers = FeishuHandlers(
        store=store,
        history=FakeHistory(),
        dispatcher=dispatcher,
        router=router,
        config=config,
        elector=FakeElector(),
    )
    return handlers, router, dispatcher, store


class FeishuCardsTest(unittest.TestCase):
    def test_card_with_cancel_action(self):
        card = build_card(
            "[t1] 排队中", actions=[{"action": "cancel", "task_id": "t1"}]
        )
        self.assertEqual(card["header"]["template"], "blue")
        self.assertEqual(card["elements"][0]["text"]["content"], "[t1] 排队中")
        button = card["elements"][1]["actions"][0]
        self.assertEqual(button["value"], {"action": "cancel", "task_id": "t1"})

    def test_terminal_status_colors(self):
        self.assertEqual(build_card("[t1] 已完成")["header"]["template"], "green")
        self.assertEqual(build_card("[t1] 失败\n原因: x")["header"]["template"], "red")
        self.assertEqual(build_card("[t1] 已取消")["header"]["template"], "grey")

    def test_card_without_actions_has_no_button(self):
        card = build_card("hello")
        self.assertEqual(len(card["elements"]), 1)

    def test_long_text_truncated(self):
        card = build_card("a" * (CARD_MAX_TEXT + 100))
        content = card["elements"][0]["text"]["content"]
        self.assertEqual(len(content), CARD_MAX_TEXT + 1)
        self.assertTrue(content.endswith("…"))


class FeishuHandlersTest(unittest.IsolatedAsyncioTestCase):
    async def test_non_admin_and_group_messages_ignored(self):
        handlers, router, dispatcher, _ = make_handlers(
            SubmitResult(ok=True, message="ok", task_id="t1", created=True)
        )
        await handlers.handle_message(
            "ou_other", "oc_1", "p2p", "/dl https://example.com/v"
        )
        await handlers.handle_message(
            "ou_admin", "oc_1", "group", "/dl https://example.com/v"
        )
        self.assertEqual(router.sent, [])
        self.assertEqual(dispatcher.calls, [])

    async def test_admin_dl_submits_with_feishu_source(self):
        handlers, router, dispatcher, store = make_handlers(
            SubmitResult(
                ok=True,
                message="已受理任务 t1（解析中）",
                task_id="t1",
                created=True,
            )
        )
        await handlers.handle_message(
            "ou_admin", "oc_1", "p2p", "/dl https://example.com/v"
        )
        self.assertEqual(len(dispatcher.calls), 1)
        call = dispatcher.calls[0]
        self.assertEqual(call["source"], "feishu")
        self.assertEqual(call["chat_id"], "ou_admin")
        self.assertEqual(call["user_id"], "ou_admin")
        self.assertEqual(call["term"], "7")
        self.assertEqual(router.sent[0]["source"], "feishu")
        self.assertEqual(
            router.sent[0]["actions"], [{"action": "cancel", "task_id": "t1"}]
        )
        self.assertEqual(store.fields["t1"]["message_id"], "om_1")

    async def test_plain_url_and_mention_cleanup(self):
        handlers, _, dispatcher, _ = make_handlers(
            SubmitResult(ok=True, message="ok", task_id="t1", created=True)
        )
        await handlers.handle_message(
            "ou_admin",
            "oc_1",
            "p2p",
            "@_user_1 https://example.com/v",
        )
        self.assertEqual(len(dispatcher.calls), 1)
        self.assertEqual(dispatcher.calls[0]["url"], "https://example.com/v")

    async def test_duplicate_submit_reply_has_no_cancel_button(self):
        handlers, router, _, store = make_handlers(
            SubmitResult(
                ok=True,
                message="该链接已有进行中的任务 t0",
                task_id="t0",
                created=False,
            )
        )
        await handlers.handle_message(
            "ou_admin", "oc_1", "p2p", "/dl https://example.com/v"
        )
        self.assertIsNone(router.sent[0]["actions"])
        self.assertEqual(store.fields, {})

    async def test_status_batch_and_item(self):
        handlers, router, _, store = make_handlers()
        batch = TaskRecord(id="b1", kind=TaskKind.BATCH.value, status="running")
        child = TaskRecord(
            id="c1",
            kind=TaskKind.ITEM.value,
            parent_id="b1",
            index=1,
            status=TaskStatus.COMPLETED.value,
            meta={"title": "标题"},
        )
        store.tasks = {"b1": batch, "c1": child}
        store.children = {"b1": ["c1"]}
        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/status b1")
        self.assertIn("[b1] 批次状态: running", router.sent[-1]["text"])
        self.assertIn("完成 1 / 1，失败 0", router.sent[-1]["text"])
        self.assertIn("1. c1 completed 标题", router.sent[-1]["text"])

        item = TaskRecord(id="i1", status=TaskStatus.QUEUED.value)
        store.tasks["i1"] = item
        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/status i1")
        self.assertEqual(router.sent[-1]["text"], "[i1] 排队中")

        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/status nope")
        self.assertEqual(router.sent[-1]["text"], "任务不存在或已过期")

    async def test_cancel_history_queue_and_help(self):
        handlers, router, _, store = make_handlers()
        task = TaskRecord(id="t1", status=TaskStatus.RUNNING.value)
        store.tasks["t1"] = task

        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/cancel t1")
        self.assertEqual(store.cancelled, ["t1"])
        self.assertEqual(router.sent[-1]["text"], "已请求取消 t1")

        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/history")
        self.assertEqual(router.sent[-1]["text"], "暂无历史记录")

        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/queue")
        self.assertEqual(router.sent[-1]["text"], "当前没有进行中的任务")

        await handlers.handle_message("ou_admin", "oc_1", "p2p", "hello")
        self.assertEqual(router.sent[-1]["text"], FEISHU_HELP_TEXT)

        await handlers.handle_message("ou_admin", "oc_1", "p2p", "/unknown")
        self.assertIn("未知命令", router.sent[-1]["text"])

    async def test_handler_exception_is_reported(self):
        handlers, router, _, _ = make_handlers(dispatcher_error=RuntimeError("boom"))
        await handlers.handle_message(
            "ou_admin", "oc_1", "p2p", "/dl https://example.com/v"
        )
        self.assertIn("处理失败: boom", router.sent[-1]["text"])

    async def test_card_action_cancel(self):
        handlers, _, _, store = make_handlers()
        store.tasks["t1"] = TaskRecord(id="t1")

        result = await handlers.handle_card_action(
            "ou_other", {"action": "cancel", "task_id": "t1"}
        )
        self.assertEqual(result["toast"]["type"], "warning")
        self.assertEqual(store.cancelled, [])

        result = await handlers.handle_card_action(
            "ou_admin", {"action": "cancel", "task_id": "t1"}
        )
        self.assertEqual(result["toast"]["type"], "info")
        self.assertEqual(store.cancelled, ["t1"])

        result = await handlers.handle_card_action(
            "ou_admin", {"action": "cancel", "task_id": "missing"}
        )
        self.assertEqual(result["toast"]["type"], "warning")

        self.assertIsNone(
            await handlers.handle_card_action("ou_admin", {"action": "other"})
        )


class FeishuConfigTest(unittest.TestCase):
    def test_env_overrides(self):
        env = {
            "VDL_FEISHU_ENABLED": "true",
            "VDL_FEISHU_APP_ID": "cli_x",
            "VDL_FEISHU_APP_SECRET": "secret",
            "VDL_FEISHU_ADMIN_OPEN_ID": "ou_admin",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch.dict(os.environ, {"VDL_CONFIG": ""}, clear=False):
                settings = load_settings()
        self.assertTrue(settings.feishu.enabled)
        self.assertEqual(settings.feishu.app_id, "cli_x")
        self.assertEqual(settings.feishu.app_secret, "secret")
        self.assertEqual(settings.feishu.admin_open_id, "ou_admin")

    def test_disabled_by_default(self):
        self.assertFalse(Settings().feishu.enabled)


class FakeLeaderHandlers:
    def __init__(self):
        self.messages = []
        self.actions = []

    async def handle_message(self, **kwargs):
        self.messages.append(kwargs)

    async def handle_card_action(self, open_id, value):
        self.actions.append((open_id, value))
        return {"toast": {"type": "info", "content": "ok"}}


class FeishuBotTest(unittest.IsolatedAsyncioTestCase):
    async def test_extract_text(self):
        self.assertEqual(
            FeishuBot._extract_text(json.dumps({"text": "/dl https://a.b"})),
            "/dl https://a.b",
        )
        self.assertEqual(FeishuBot._extract_text("not-json"), "")
        self.assertEqual(FeishuBot._extract_text({"text": "hi"}), "hi")

    async def test_message_event_dispatched_and_deduped(self):
        handlers = FakeLeaderHandlers()
        bot = FeishuBot(Settings(), handlers)
        bot._leader_loop = asyncio.get_running_loop()
        event = SimpleNamespace(
            event=SimpleNamespace(
                sender=SimpleNamespace(
                    sender_id=SimpleNamespace(open_id="ou_admin")
                ),
                message=SimpleNamespace(
                    message_id="om_in_1",
                    chat_id="oc_1",
                    chat_type="p2p",
                    message_type="text",
                    content=json.dumps({"text": "/dl https://example.com/v"}),
                ),
            )
        )
        bot._on_message(event)
        bot._on_message(event)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(len(handlers.messages), 1)
        self.assertEqual(handlers.messages[0]["open_id"], "ou_admin")
        self.assertEqual(handlers.messages[0]["text"], "/dl https://example.com/v")

    async def test_non_text_message_ignored(self):
        handlers = FakeLeaderHandlers()
        bot = FeishuBot(Settings(), handlers)
        bot._leader_loop = asyncio.get_running_loop()
        event = SimpleNamespace(
            event=SimpleNamespace(
                sender=SimpleNamespace(
                    sender_id=SimpleNamespace(open_id="ou_admin")
                ),
                message=SimpleNamespace(
                    message_id="om_in_2",
                    chat_id="oc_1",
                    chat_type="p2p",
                    message_type="image",
                    content="{}",
                ),
            )
        )
        bot._on_message(event)
        await asyncio.sleep(0)
        self.assertEqual(handlers.messages, [])


if __name__ == "__main__":
    unittest.main()
