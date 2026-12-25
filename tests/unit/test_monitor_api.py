import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from fastapi.testclient import TestClient  # noqa: E402

from vdl_monitor.app import create_app  # noqa: E402
from vdl_monitor.collector import NodeNotFoundError  # noqa: E402
from vdl_monitor.config import (  # noqa: E402
    MonitorConfig,
    MonitorRedisConfig,
    MonitorSettings,
)
from vdl_monitor.models import (  # noqa: E402
    HistoryResponse,
    LeaderInfo,
    NodeTasksResponse,
    NodesResponse,
    NodeView,
    Overview,
    QueueResponse,
    StatsResponse,
)


class StubCollector:
    def __init__(self):
        self.ping_ok = True
        self.fail = False

    def _check(self):
        if self.fail:
            raise RuntimeError("redis down")

    async def ping(self):
        return self.ping_ok

    async def collect_overview(self, refresh_interval=2):
        self._check()
        return Overview(
            generated_at=1.0,
            refresh_interval=refresh_interval,
            leader=LeaderInfo(node_id="n1", term=2, lease_ttl_ms=5000, alive=True),
            nodes_total=1,
            nodes_online=1,
            nodes_offline=0,
            active_tasks=1,
            status_counts={"queued": 0, "expanding": 0, "running": 1, "uploading": 0},
            dlq_length=0,
            history_total=0,
            stats={"tasks_total": 1},
        )

    async def collect_nodes(self):
        self._check()
        return NodesResponse(
            generated_at=1.0,
            leader_node_id="n1",
            term=2,
            nodes=[NodeView(node_id="n1", role="leader", alive=True, is_leader=True)],
        )

    async def collect_node_tasks(self, node_id):
        self._check()
        if node_id != "n1":
            raise NodeNotFoundError(node_id)
        return NodeTasksResponse(
            generated_at=1.0,
            node=NodeView(node_id="n1", role="leader", alive=True, is_leader=True),
            tasks=[],
        )

    async def collect_queue(self):
        self._check()
        return QueueResponse(generated_at=1.0)

    async def collect_history(self, page=0, page_size=20):
        self._check()
        return HistoryResponse(
            generated_at=1.0,
            page=page,
            page_size=page_size,
            total=0,
            total_pages=0,
        )

    async def collect_stats(self):
        self._check()
        return StatsResponse(generated_at=1.0, stats={})


def make_client(token="", collector=None):
    settings = MonitorSettings(
        redis=MonitorRedisConfig(),
        monitor=MonitorConfig(token=token),
    )
    app = create_app(settings, collector=collector or StubCollector())
    return TestClient(app)


class MonitorApiTest(unittest.TestCase):
    def test_page_and_health(self):
        with make_client() as client:
            page = client.get("/")
            self.assertEqual(page.status_code, 200)
            self.assertIn("集群监控", page.text)
            health = client.get("/healthz")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json(), {"status": "ok", "redis": True})

    def test_token_auth(self):
        with make_client(token="secret") as client:
            self.assertEqual(client.get("/api/overview").status_code, 401)
            self.assertEqual(
                client.get("/api/overview", headers={"X-Monitor-Token": "wrong"}).status_code,
                401,
            )
            ok_header = client.get("/api/overview", headers={"X-Monitor-Token": "secret"})
            self.assertEqual(ok_header.status_code, 200)
            self.assertEqual(ok_header.json()["leader"]["node_id"], "n1")
            ok_bearer = client.get(
                "/api/overview", headers={"Authorization": "Bearer secret"}
            )
            self.assertEqual(ok_bearer.status_code, 200)

    def test_no_token_configured(self):
        with make_client() as client:
            self.assertEqual(client.get("/api/overview").status_code, 200)
            self.assertEqual(client.get("/api/nodes").status_code, 200)
            self.assertEqual(client.get("/api/queue").status_code, 200)
            self.assertEqual(client.get("/api/history").status_code, 200)
            self.assertEqual(client.get("/api/stats").status_code, 200)

    def test_node_tasks_and_404(self):
        with make_client() as client:
            ok = client.get("/api/nodes/n1/tasks")
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["node"]["node_id"], "n1")
            missing = client.get("/api/nodes/unknown/tasks")
            self.assertEqual(missing.status_code, 404)

    def test_redis_error_returns_503(self):
        collector = StubCollector()
        collector.fail = True
        with make_client(collector=collector) as client:
            response = client.get("/api/overview")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["detail"], "Redis 不可用")

    def test_health_degraded(self):
        collector = StubCollector()
        collector.ping_ok = False
        with make_client(collector=collector) as client:
            response = client.get("/healthz")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["redis"], False)


if __name__ == "__main__":
    unittest.main()
