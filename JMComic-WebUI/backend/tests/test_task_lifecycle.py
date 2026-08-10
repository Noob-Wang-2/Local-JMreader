from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from backend.app import App
from backend.database import Database


class RecordingScanner:
    def __init__(self) -> None:
        self.called = False

    def scan(self, changed_names=None, force=False, is_cancelled=None):
        self.called = True
        return {"added": 0, "changed": 0, "issues": 0}


class TaskLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.app = App.__new__(App)
        self.app.db = Database(Path(self.temporary.name) / "library.db")
        self.app.task_events = {}
        self.app.task_lock = threading.Lock()
        self.app.maintenance_lock = threading.Lock()
        self.app.scanner = RecordingScanner()

    def tearDown(self) -> None:
        close = getattr(self.app.db, "close", None)
        if close:
            close()
        self.temporary.cleanup()

    def test_cancelled_waiting_scan_never_starts(self) -> None:
        task_id = self.app.create_task("scan", {"changed_names": None, "force": False})
        self.assertTrue(self.app.cancel_task(task_id))

        self.app._run_scan(task_id, None)

        row = self.app.db.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
        self.assertEqual(row["status"], "cancelled")
        self.assertFalse(self.app.scanner.called)
        self.assertNotIn(task_id, self.app.task_events)

    def test_database_close_releases_its_connection(self) -> None:
        path = Path(self.temporary.name) / "close-test.db"
        database = Database(path)
        database.execute("SELECT 1").fetchone()
        database.close()
        path.unlink()
        self.assertFalse(path.exists())

    def test_expired_title_import_previews_are_removed(self) -> None:
        self.app.title_imports = {
            "expired": {"expires_at": 9.0},
            "active": {"expires_at": 11.0},
        }
        self.app.title_import_lock = threading.Lock()
        self.app.prune_title_imports(now=10.0)
        self.assertEqual(set(self.app.title_imports), {"active"})


if __name__ == "__main__":
    unittest.main()
