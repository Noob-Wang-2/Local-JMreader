from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.app import App
from backend.services.downloader import (
    CANCELLED_MESSAGE,
    DownloadCancelled,
    download_album_with_cancellation,
)


class DownloadCancellationTests(unittest.TestCase):
    def test_aggregated_upstream_errors_become_one_download_cancelled(self) -> None:
        cancelled = threading.Event()
        aggregated = RuntimeError(
            [
                ("JmImageDetail(image-1)", DownloadCancelled(CANCELLED_MESSAGE)),
                ("JmImageDetail(image-2)", DownloadCancelled(CANCELLED_MESSAGE)),
            ]
        )

        def download_album() -> None:
            cancelled.set()
            raise aggregated

        with self.assertRaisesRegex(DownloadCancelled, f"^{CANCELLED_MESSAGE}$") as caught:
            download_album_with_cancellation(download_album, cancelled.is_set)

        self.assertIs(caught.exception.__cause__, aggregated)

    def test_non_cancelled_upstream_error_is_preserved(self) -> None:
        upstream_error = RuntimeError("网络错误")

        def download_album() -> None:
            raise upstream_error

        with self.assertRaises(RuntimeError) as caught:
            download_album_with_cancellation(download_album, lambda: False)

        self.assertIs(caught.exception, upstream_error)

    def test_single_worker_continues_after_cancelled_task(self) -> None:
        app = App.__new__(App)
        app.task_events = {"cancelled": threading.Event(), "next": threading.Event()}
        app.task_events["cancelled"].set()
        app.mark_running = lambda task_id: None
        updates: dict[str, dict[str, object]] = {}
        app.update_task = lambda task_id, **fields: updates.setdefault(task_id, {}).update(fields)

        class FakeDatabase:
            def execute(self, query: str, params: tuple[str, ...]):
                class Result:
                    @staticmethod
                    def fetchone():
                        return {"processed": 0, "total": 0}

                return Result()

        class FakeDownloader:
            def download(self, external_id, title, task_id, is_cancelled, update):
                if task_id == "cancelled":
                    raise DownloadCancelled(CANCELLED_MESSAGE)
                return Path(f"{external_id} {title}")

        app.db = FakeDatabase()
        app.downloader = FakeDownloader()

        with ThreadPoolExecutor(max_workers=1) as worker:
            first = worker.submit(app._run_download, "cancelled", "1", "第一本")
            second = worker.submit(app._run_download, "next", "2", "第二本")
            first.result(timeout=2)
            second.result(timeout=2)

        self.assertEqual(updates["cancelled"]["status"], "cancelled")
        self.assertEqual(updates["cancelled"]["error"], CANCELLED_MESSAGE)
        self.assertEqual(updates["next"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
