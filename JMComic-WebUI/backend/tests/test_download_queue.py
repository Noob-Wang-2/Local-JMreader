from __future__ import annotations

import unittest
import tempfile
import threading
from pathlib import Path

from backend.app import App
from backend.database import Database


class RecordingExecutor:
    def __init__(self) -> None:
        self.submissions = []

    def submit(self, function, *args):
        self.submissions.append((function, args))


class DownloadQueueTests(unittest.TestCase):
    def test_batch_queue_is_bounded_deduplicated_and_does_not_fetch_titles(self) -> None:
        app = App.__new__(App)
        queued: list[tuple[str, str]] = []
        app.maintenance_lock = threading.RLock()
        app.start_download = lambda external_id, title="": queued.append((external_id, title)) or f"task-{external_id}"

        result = app.queue_download_batch([" 123 ", "123", "bad", "456"])

        self.assertEqual(queued, [("123", ""), ("456", "")])
        self.assertEqual(result["task_ids"], ["task-123", "task-456"])
        with self.assertRaises(ValueError):
            app.queue_download_batch([str(index) for index in range(101)])

    def test_repeated_batch_request_reuses_active_download_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = App.__new__(App)
            app.db = Database(Path(temp) / "library.db")
            app.task_lock = threading.Lock()
            app.maintenance_lock = threading.RLock()
            app.task_events = {}
            app.download_tasks = RecordingExecutor()
            app.find_album_dir = lambda external_id: None

            first = app.queue_download_batch(["123"])
            second = app.queue_download_batch(["123"])

            self.assertEqual(len(app.download_tasks.submissions), 1)
            self.assertEqual(second["items"][0]["status"], "already_queued")
            self.assertEqual(second["items"][0]["task_id"], first["items"][0]["task_id"])
            app.db.close()

    def test_concurrent_batch_requests_create_only_one_download_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = App.__new__(App)
            app.db = Database(Path(temp) / "library.db")
            app.task_lock = threading.Lock()
            app.maintenance_lock = threading.RLock()
            app.task_events = {}
            app.download_tasks = RecordingExecutor()
            app.find_album_dir = lambda external_id: None
            barrier = threading.Barrier(2)
            results = []

            def queue() -> None:
                try:
                    barrier.wait()
                    results.append(app.queue_download_batch(["789"]))
                finally:
                    app.db.close()

            threads = [threading.Thread(target=queue) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(len(app.download_tasks.submissions), 1)
            self.assertEqual({result["items"][0]["status"] for result in results}, {"queued", "already_queued"})
            app.db.close()


if __name__ == "__main__":
    unittest.main()
