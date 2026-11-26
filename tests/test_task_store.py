# -*- coding: utf-8 -*-
import os
import tempfile
import threading
import unittest
from pathlib import Path

from cli import paths, task_store


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="ariadm-task-test-")
        self.orig_cache = paths.cache_dir
        paths.cache_dir = lambda: Path(self.temp_dir)

    def tearDown(self):
        paths.cache_dir = self.orig_cache

    def test_upsert_and_load(self):
        task_store.upsert_task("t123", {
            "url": "https://example.com/test.zip",
            "title": "test.zip",
            "progress": 50.0,
            "status": "downloading",
        })
        tasks = task_store.load_tasks()
        self.assertIn("t123", tasks)
        self.assertEqual(tasks["t123"]["title"], "test.zip")
        self.assertEqual(tasks["t123"]["progress"], 50.0)
        self.assertEqual(tasks["t123"]["kind"], "archive")

    def test_clear_completed(self):
        task_store.upsert_task("t1", {"status": "completed"})
        task_store.upsert_task("t2", {"status": "downloading"})
        count = task_store.clear_completed_tasks()
        self.assertEqual(count, 1)
        tasks = task_store.load_tasks()
        self.assertNotIn("t1", tasks)
        self.assertIn("t2", tasks)

    def test_delete_task(self):
        task_store.upsert_task("t3", {"title": "delete_me"})
        self.assertTrue(task_store.delete_task("t3"))
        self.assertIsNone(task_store.get_task("t3"))

    def test_retention_trims_oldest_terminal_and_keeps_active(self):
        orig = os.environ.get("ARIADM_MAX_TASKS")
        os.environ["ARIADM_MAX_TASKS"] = "50"
        try:
            tasks = {}
            for i in range(60):
                tasks[f"term-{i:03d}"] = {
                    "id": f"term-{i:03d}",
                    "status": "completed",
                    "created_at": float(i),
                    "updated_at": float(i),
                }
            trimmed = task_store.apply_retention(tasks)
            self.assertEqual(len(trimmed), 50)
            self.assertNotIn("term-000", trimmed)
            self.assertIn("term-059", trimmed)

            # 50 terminal + 3 active -> 50 total, all 3 active preserved
            for a in range(3):
                trimmed[f"act-{a}"] = {
                    "id": f"act-{a}",
                    "status": "downloading",
                    "created_at": 0.0,
                    "updated_at": 0.0,
                }
            trimmed2 = task_store.apply_retention(trimmed)
            self.assertEqual(len(trimmed2), 50)
            for a in range(3):
                self.assertIn(f"act-{a}", trimmed2)
        finally:
            if orig is None:
                os.environ.pop("ARIADM_MAX_TASKS", None)
            else:
                os.environ["ARIADM_MAX_TASKS"] = orig

    def test_concurrent_upserts_preserve_active_tasks(self):
        orig = os.environ.get("ARIADM_MAX_TASKS")
        os.environ["ARIADM_MAX_TASKS"] = "50"
        try:
            task_store.upsert_task("active-main", {"status": "downloading", "title": "keep"})
            errors = []

            def worker(idx):
                try:
                    task_store.upsert_task(f"bg-{idx}", {"status": "completed", "title": f"bg-{idx}"})
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(60)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            loaded = task_store.load_tasks()
            self.assertIn("active-main", loaded)
            self.assertEqual(len(loaded), 50)
        finally:
            if orig is None:
                os.environ.pop("ARIADM_MAX_TASKS", None)
            else:
                os.environ["ARIADM_MAX_TASKS"] = orig

    def test_sanitize_task_data_strips_proc(self):
        clean = task_store.sanitize_task_data({
            "id": "t1",
            "title": "ok",
            "proc": object(),
            "bad": object(),
        })
        self.assertEqual(clean, {"id": "t1", "title": "ok"})


if __name__ == "__main__":
    unittest.main()
