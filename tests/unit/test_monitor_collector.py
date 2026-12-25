import asyncio
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.core.keys import Keys  # noqa: E402
from vdl_monitor.collector import MonitorCollector, NodeNotFoundError  # noqa: E402


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def hgetall(self, key):
        self.ops.append(("hgetall", key))
        return self

    def pttl(self, key):
        self.ops.append(("pttl", key))
        return self

    def get(self, key):
        self.ops.append(("get", key))
        return self

    async def execute(self):
        results = []
        for op, key in self.ops:
            results.append(await getattr(self.redis, op)(key))
        return results


class FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.strings = {}
        self.ttls = {}
        self.sets = {}
        self.zsets = {}
        self.lengths = {}
        self.groups = []
        self.consumers = []
        self.pending = {"pending": 0, "min": None, "max": None, "consumers": []}
        self.dlq_entries = []
        self.ping_ok = True

    async def ping(self):
        return self.ping_ok

    async def get(self, key):
        return self.strings.get(key)

    async def pttl(self, key):
        return self.ttls.get(key, -2)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def scard(self, key):
        return len(self.sets.get(key, set()))

    async def xlen(self, key):
        return self.lengths.get(key, 0)

    async def xrevrange(self, key, count=20):
        return list(self.dlq_entries)[:count]

    async def zcard(self, key):
        return len(self.zsets.get(key, {}))

    async def zrevrange(self, key, start, end):
        items = sorted(
            self.zsets.get(key, {}).items(), key=lambda item: item[1], reverse=True
        )
        return [member for member, _ in items[start : end + 1]]

    async def xinfo_groups(self, key):
        return list(self.groups)

    async def xinfo_consumers(self, key, group):
        return list(self.consumers)

    async def xpending(self, key, group):
        return dict(self.pending)

    def pipeline(self):
        return FakePipeline(self)


def _task(task_id, kind, status, worker_id="", progress=None, meta=None, **extra):
    data = {
        "id": task_id,
        "kind": kind,
        "status": status,
        "worker_id": worker_id,
        "url": "https://example.com/" + task_id,
        "platform": "youtube",
        "progress": json.dumps(progress or {}),
        "meta": json.dumps(meta or {}),
        "attempts": "1",
        "max_attempts": "3",
        "created_at": "1700000000",
        "updated_at": "1700000010",
    }
    data.update({k: str(v) for k, v in extra.items()})
    return data


def build_collector():
    keys = Keys("vdl:")
    fake = FakeRedis()
    fake.strings[keys.leader] = "node-a"
    fake.ttls[keys.leader] = 9000
    fake.strings[keys.leader_term] = "3"
    fake.hashes[keys.nodes] = {
        "node-a": json.dumps(
            {
                "node_id": "node-a",
                "version": "0.1.0",
                "concurrency": 2,
                "started_at": "1700000000",
                "role": "leader",
            }
        ),
        "node-b": json.dumps(
            {
                "node_id": "node-b",
                "version": "0.1.0",
                "concurrency": 2,
                "started_at": "1700000100",
                "role": "worker",
            }
        ),
    }
    fake.ttls[keys.node_hb("node-a")] = 12000
    fake.ttls[keys.node_hb("node-b")] = -2

    fake.sets[keys.tasks_active] = {"t1", "t2", "t3", "t4", "t5", "t6"}
    fake.hashes[keys.task("t1")] = _task(
        "t1",
        "item",
        "running",
        worker_id="node-a",
        progress={
            "stage": "downloading",
            "percent": 42.5,
            "speed": 1024,
            "eta": 30,
            "downloaded": 100,
            "total": 200,
        },
        meta={"title": "视频一", "quality_selected": "1080p"},
        created_at="1700000001",
        started_at="1700000002",
    )
    fake.ttls[keys.task_lease("t1")] = 45000

    fake.hashes[keys.task("t2")] = _task(
        "t2",
        "item",
        "uploading",
        worker_id="node-b",
        progress={"stage": "uploading", "percent": 80},
        meta={"title": "视频二"},
        created_at="1700000003",
        started_at="1700000004",
    )
    fake.ttls[keys.task_lease("t2")] = 30000

    fake.hashes[keys.task("t3")] = _task(
        "t3",
        "item",
        "queued",
        worker_id="node-a",
        created_at="1700000005",
    )
    fake.hashes[keys.task("t4")] = _task(
        "t4",
        "batch",
        "expanding",
        worker_id="node-a",
        meta={"title": "批次一"},
        created_at="1700000006",
        started_at="1700000007",
    )
    fake.ttls[keys.task_lease("t4")] = 50000

    fake.hashes[keys.task("t5")] = _task(
        "t5",
        "batch",
        "running",
        worker_id="node-a",
        progress={"done": 1, "total": 2, "percent": 50},
        meta={"title": "批次二"},
        created_at="1700000008",
    )
    fake.hashes[keys.task("t6")] = _task(
        "t6",
        "item",
        "running",
        worker_id="node-a",
        progress={"stage": "downloading", "percent": 10},
        created_at="1700000009",
    )
    fake.ttls[keys.task_lease("t6")] = -2

    fake.lengths[keys.tasks_stream] = 99
    fake.lengths[keys.tasks_dlq] = 2
    fake.groups = [
        {
            "name": "workers",
            "consumers": 2,
            "pending": 0,
            "last-delivered-id": "10-0",
            "entries-read": 5,
            "lag": 0,
        }
    ]
    fake.consumers = [
        {"name": "node-a", "pending": 0, "idle": 1200, "inactive": -1}
    ]
    fake.dlq_entries = [
        ("11-0", {"task_id": "bad1", "error": "too_large", "finished_at": "1700000200"}),
        ("10-0", {"task_id": "bad2", "error": "network", "finished_at": "1700000190"}),
    ]
    fake.hashes[keys.stats] = {"tasks_total": "10", "completed": "5", "failed": "1"}
    fake.zsets[keys.history] = {"h1": 100, "h2": 200}
    fake.hashes[keys.task("h1")] = _task(
        "h1",
        "item",
        "completed",
        meta={"title": "历史一", "quality_selected": "720p"},
        created_at="1700000000",
        finished_at="100",
    )
    fake.hashes[keys.task("h2")] = _task(
        "h2",
        "item",
        "failed",
        meta={"title": "历史二"},
        created_at="1700000001",
        finished_at="200",
        error="too_large",
    )
    return MonitorCollector(fake, keys), fake, keys


class MonitorCollectorTest(unittest.TestCase):
    def test_overview(self):
        collector, _, _ = build_collector()
        data = asyncio.run(collector.collect_overview(refresh_interval=3))
        self.assertTrue(data.redis_ok)
        self.assertEqual(data.refresh_interval, 3)
        self.assertEqual(data.leader.node_id, "node-a")
        self.assertEqual(data.leader.term, 3)
        self.assertEqual(data.leader.lease_ttl_ms, 9000)
        self.assertTrue(data.leader.alive)
        self.assertEqual(data.nodes_total, 2)
        self.assertEqual(data.nodes_online, 1)
        self.assertEqual(data.nodes_offline, 1)
        self.assertEqual(data.active_tasks, 6)
        self.assertEqual(data.status_counts["queued"], 1)
        self.assertEqual(data.status_counts["expanding"], 1)
        self.assertEqual(data.status_counts["running"], 3)
        self.assertEqual(data.status_counts["uploading"], 1)
        self.assertEqual(data.dlq_length, 2)
        self.assertEqual(data.history_total, 2)
        self.assertEqual(data.stats["tasks_total"], 10)

    def test_nodes_and_node_tasks(self):
        collector, _, _ = build_collector()
        nodes = asyncio.run(collector.collect_nodes())
        self.assertEqual(nodes.leader_node_id, "node-a")
        by_id = {node.node_id: node for node in nodes.nodes}
        self.assertEqual(by_id["node-a"].role, "leader")
        self.assertTrue(by_id["node-a"].alive)
        self.assertTrue(by_id["node-a"].is_leader)
        self.assertEqual(by_id["node-a"].current_tasks, 2)
        self.assertEqual(by_id["node-a"].utilization, 1.0)
        self.assertEqual(by_id["node-b"].role, "offline")
        self.assertFalse(by_id["node-b"].alive)
        self.assertFalse(by_id["node-b"].is_leader)
        self.assertEqual(by_id["node-b"].current_tasks, 1)
        self.assertEqual(by_id["node-b"].utilization, 0.5)

        node_a_tasks = asyncio.run(collector.collect_node_tasks("node-a"))
        self.assertEqual([task.id for task in node_a_tasks.tasks], ["t1", "t4"])
        self.assertEqual(node_a_tasks.tasks[0].phase, "downloading")
        self.assertEqual(node_a_tasks.tasks[0].title, "视频一")
        self.assertEqual(node_a_tasks.tasks[0].percent, 42.5)
        self.assertEqual(node_a_tasks.tasks[0].lease_ttl_ms, 45000)
        self.assertEqual(node_a_tasks.tasks[1].phase, "expanding")

        node_b_tasks = asyncio.run(collector.collect_node_tasks("node-b"))
        self.assertEqual([task.id for task in node_b_tasks.tasks], ["t2"])
        self.assertEqual(node_b_tasks.tasks[0].phase, "uploading")

        with self.assertRaises(NodeNotFoundError):
            asyncio.run(collector.collect_node_tasks("missing"))

    def test_queue(self):
        collector, _, _ = build_collector()
        data = asyncio.run(collector.collect_queue())
        self.assertEqual(data.total_active, 6)
        self.assertEqual([task.id for task in data.waiting], ["t3", "t4"])
        self.assertEqual(data.stream.length, 99)
        self.assertIsNotNone(data.stream.group)
        self.assertEqual(data.stream.group.name, "workers")
        self.assertEqual(data.stream.group.lag, 0)
        self.assertEqual(data.stream.group.pending, 0)
        self.assertEqual(data.stream.group.consumers, 2)
        self.assertEqual(data.stream.group.entries_read, 5)
        self.assertEqual(len(data.stream.consumers), 1)
        self.assertEqual(data.stream.consumers[0].name, "node-a")
        self.assertEqual(data.stream.pending_detail["pending"], 0)
        self.assertEqual(data.dlq.length, 2)
        self.assertEqual([entry.task_id for entry in data.dlq.recent], ["bad1", "bad2"])
        self.assertEqual(data.dlq.recent[0].error, "too_large")

    def test_history_and_stats(self):
        collector, _, _ = build_collector()
        page0 = asyncio.run(collector.collect_history(page=0, page_size=1))
        self.assertEqual(page0.total, 2)
        self.assertEqual(page0.total_pages, 2)
        self.assertEqual(page0.page, 0)
        self.assertEqual(page0.page_size, 1)
        self.assertEqual([item.id for item in page0.items], ["h2"])
        self.assertEqual(page0.items[0].status, "failed")
        self.assertEqual(page0.items[0].error, "too_large")

        page1 = asyncio.run(collector.collect_history(page=1, page_size=1))
        self.assertEqual([item.id for item in page1.items], ["h1"])
        self.assertEqual(page1.items[0].title, "历史一")
        self.assertEqual(page1.items[0].quality, "720p")

        stats = asyncio.run(collector.collect_stats())
        self.assertEqual(stats.stats["completed"], 5)
        self.assertEqual(stats.active_tasks, 6)
        self.assertEqual(stats.history_total, 2)
        self.assertEqual(stats.dlq_length, 2)

    def test_ping(self):
        collector, fake, _ = build_collector()
        self.assertTrue(asyncio.run(collector.ping()))
        fake.ping_ok = False
        self.assertFalse(asyncio.run(collector.ping()))


if __name__ == "__main__":
    unittest.main()
