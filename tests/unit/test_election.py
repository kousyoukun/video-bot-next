import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.core import scripts  # noqa: E402
from vdl.core.keys import Keys  # noqa: E402
from vdl.node.election import LeaderElector  # noqa: E402


class ScriptedRedis:
    def __init__(self, acquire=None, renew=None, check=None):
        self.acquire = list(acquire or [1])
        self.renew = list(renew or [1])
        self.check = list(check or [1])
        self.released = 0

    @staticmethod
    def _next(items):
        if not items:
            return -1
        value = items.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value

    async def eval(self, script, numkeys, *args):
        if script == scripts.LEADER_ACQUIRE:
            return self._next(self.acquire)
        if script == scripts.LEADER_RENEW:
            return self._next(self.renew)
        if script == scripts.LEADER_RELEASE:
            self.released += 1
            return 1
        if script == scripts.LEADER_CHECK:
            return self._next(self.check)
        raise AssertionError("unexpected script")


class LeaderElectorGraceTest(unittest.TestCase):
    def test_renew_timeout_keeps_leader_within_grace(self):
        redis = ScriptedRedis(renew=[TimeoutError("redis timeout")])
        elector = LeaderElector(
            redis, Keys("vdl:"), "n1", lease_ttl=30, grace_margin=5
        )
        elector.is_leader = True
        elector.term = 1
        elector._last_renew_ok = time.monotonic()
        ok = asyncio.run(elector.renew())
        self.assertFalse(ok)
        self.assertTrue(elector.is_leader)
        self.assertEqual(elector._renew_failures, 1)
        self.assertGreater(elector.grace_remaining(), 0)

    def test_fencing_failure_loses_leader_immediately(self):
        redis = ScriptedRedis(renew=[-1])
        lost = []

        async def on_lose():
            lost.append("lost")

        async def run():
            elector = LeaderElector(
                redis,
                Keys("vdl:"),
                "n1",
                lease_ttl=30,
                grace_margin=5,
                on_lose_leader=on_lose,
            )
            elector.is_leader = True
            elector.term = 2
            elector._last_renew_ok = time.monotonic()
            ok = await elector.renew()
            await asyncio.sleep(0.01)
            return ok, elector

        ok, elector = asyncio.run(run())
        self.assertFalse(ok)
        self.assertFalse(elector.is_leader)
        self.assertEqual(elector.last_lost_reason, "fencing_failed")
        self.assertEqual(lost, ["lost"])

    def test_become_callback_does_not_block_election_loop(self):
        redis = ScriptedRedis(acquire=[7])

        async def slow_become(term):
            await asyncio.sleep(10)

        async def run():
            elector = LeaderElector(
                redis,
                Keys("vdl:"),
                "n1",
                on_become_leader=slow_become,
            )
            started = time.monotonic()
            acquired = await elector.try_acquire()
            elapsed = time.monotonic() - started
            await asyncio.sleep(0)
            pending = list(elector._callback_tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            return acquired, elapsed, elector

        acquired, elapsed, elector = asyncio.run(run())
        self.assertTrue(acquired)
        self.assertTrue(elector.is_leader)
        self.assertEqual(elector.term, 7)
        self.assertLess(elapsed, 0.2)

    def test_grace_exhausted_steps_down(self):
        redis = ScriptedRedis(
            acquire=[1, -1, -1, -1],
            renew=[TimeoutError("redis timeout") for _ in range(50)],
        )
        lost_event = asyncio.Event()

        async def run():
            async def on_lose():
                lost_event.set()

            elector = LeaderElector(
                redis,
                Keys("vdl:"),
                "n1",
                lease_ttl=0.25,
                renew_interval=0.05,
                renew_retry_interval=0.01,
                grace_margin=0.05,
                on_lose_leader=on_lose,
                acquire_backoff_base=0.001,
                acquire_backoff_max=0.002,
            )
            task = asyncio.create_task(elector.run())
            await asyncio.wait_for(lost_event.wait(), timeout=2)
            elector.stop()
            await asyncio.wait_for(task, timeout=1)
            return elector

        elector = asyncio.run(run())
        self.assertFalse(elector.is_leader)
        self.assertEqual(elector.last_lost_reason, "grace_exhausted")

    def test_acquire_retries_with_backoff_and_recovers(self):
        redis = ScriptedRedis(
            acquire=[
                TimeoutError("timeout 1"),
                TimeoutError("timeout 2"),
                3,
            ],
            renew=[3, 3, 3],
        )
        acquired_event = asyncio.Event()

        async def run():
            async def on_become(term):
                acquired_event.set()

            elector = LeaderElector(
                redis,
                Keys("vdl:"),
                "n1",
                lease_ttl=1,
                renew_interval=0.02,
                renew_retry_interval=0.01,
                grace_margin=0.1,
                on_become_leader=on_become,
                acquire_backoff_base=0.001,
                acquire_backoff_max=0.002,
            )
            task = asyncio.create_task(elector.run())
            await asyncio.wait_for(acquired_event.wait(), timeout=1)
            elector.stop()
            await asyncio.wait_for(task, timeout=1)
            return elector

        elector = asyncio.run(run())
        self.assertTrue(elector.is_leader)
        self.assertEqual(elector.term, 3)
        self.assertEqual(elector._acquire_failures, 0)


if __name__ == "__main__":
    unittest.main()
