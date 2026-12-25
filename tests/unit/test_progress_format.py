import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from vdl.core.models import TaskRecord, TaskStatus  # noqa: E402
from vdl.leader.progress import _running_summary, format_task_text  # noqa: E402


class ProgressFormatTest(unittest.TestCase):
    def test_running_download_shows_node_and_phase(self):
        task = TaskRecord(
            id="t1",
            status=TaskStatus.RUNNING.value,
            worker_id="node-a",
            progress={
                "stage": "downloading",
                "percent": 45.0,
                "speed": 1024,
                "eta": 5,
            },
        )
        text = format_task_text(task, task.progress)
        self.assertIn("节点: node-a", text)
        self.assertIn("下载中 45.0%", text)
        self.assertIn("1.0KB/s", text)
        self.assertIn("ETA 00:05", text)

    def test_uploading_status_wins_over_stale_download_stage(self):
        task = TaskRecord(
            id="t2",
            status=TaskStatus.UPLOADING.value,
            worker_id="node-b",
            progress={"stage": "downloading", "percent": 30.0, "speed": 2048, "eta": 3},
        )
        text = format_task_text(task, task.progress)
        self.assertIn("节点: node-b", text)
        self.assertIn("上传中 30.0%", text)
        self.assertNotIn("下载中", text)
        self.assertNotIn("ETA", text)

    def test_node_falls_back_to_progress_node_id(self):
        task = TaskRecord(
            id="t3",
            status=TaskStatus.RUNNING.value,
            progress={"stage": "downloading", "node_id": "node-c", "percent": 10.0},
        )
        text = format_task_text(task, task.progress)
        self.assertIn("节点: node-c", text)
        self.assertIn("下载中 10.0%", text)

    def test_node_unknown_when_missing(self):
        task = TaskRecord(id="t4", status=TaskStatus.RUNNING.value, progress={"percent": 1.0})
        text = format_task_text(task, task.progress)
        self.assertIn("节点: 未知节点", text)

    def test_batch_running_summary_lists_node_phase_percent(self):
        children = [
            TaskRecord(
                id="c1",
                worker_id="node-a",
                status=TaskStatus.RUNNING.value,
                progress={"stage": "downloading", "percent": 18.0},
            ),
            TaskRecord(
                id="c2",
                worker_id="node-b",
                status=TaskStatus.UPLOADING.value,
                progress={"stage": "uploading", "percent": 50.0},
            ),
        ]
        summary = _running_summary(children)
        self.assertEqual(summary, "node-a(下载中 18%), node-b(上传中 50%)")

    def test_batch_running_summary_without_running(self):
        self.assertEqual(_running_summary([]), "等待调度")


if __name__ == "__main__":
    unittest.main()
