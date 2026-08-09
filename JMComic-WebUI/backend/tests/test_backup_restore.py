from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app import App
from backend.database import Database


class BackupRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.app = App.__new__(App)
        self.app.db = Database(self.root / "library.db")
        self.app.task_events = {}
        self.app.task_lock = __import__("threading").Lock()
        self.app.maintenance_lock = __import__("threading").Lock()
        self.app.db.execute(
            "INSERT INTO library_items(id, title, root_relpath, added_at, created_at, updated_at) "
            "VALUES ('comic:1', '测试漫画', '1 测试漫画', 'now', 'now', 'now')"
        )
        self.app.db.execute(
            "INSERT INTO reading_progress(item_id, layout, book_id, page_index, anchor_offset, updated_at) "
            "VALUES ('comic:1', 'vertical', 'P1', 3, .25, 'now')"
        )
        self.app.db.commit()

    def tearDown(self) -> None:
        close = getattr(self.app.db, "close", None)
        if close:
            close()
        self.temporary.cleanup()

    def test_backup_round_trip_preserves_reading_progress(self) -> None:
        backup_dir = self.root / "backups"
        backup_dir.mkdir()
        with patch("backend.app.BACKUP_DIR", backup_dir):
            result = self.app.backup()

        self.app.db.execute("DELETE FROM reading_progress")
        self.app.db.commit()
        self.app.restore(Path(result["path"]))

        progress = self.app.db.execute(
            "SELECT layout, book_id, page_index, anchor_offset FROM reading_progress WHERE item_id='comic:1'"
        ).fetchone()
        self.assertIsNotNone(progress)
        self.assertEqual((progress["layout"], progress["book_id"], progress["page_index"]), ("vertical", "P1", 3))

    def test_invalid_backup_cannot_erase_existing_library(self) -> None:
        path = self.root / "invalid.json"
        path.write_text(json.dumps({"version": 2, "tables": {}}), encoding="utf-8")

        with self.assertRaises(ValueError):
            self.app.restore(path)

        count = self.app.db.execute("SELECT COUNT(*) AS count FROM library_items").fetchone()["count"]
        self.assertEqual(count, 1)

    def test_two_backups_created_in_same_second_use_distinct_paths(self) -> None:
        backup_dir = self.root / "backups"
        backup_dir.mkdir()
        with patch("backend.app.BACKUP_DIR", backup_dir):
            first = self.app.backup()
            second = self.app.backup()
        self.assertNotEqual(first["path"], second["path"])

    def test_legacy_v1_backup_without_reading_progress_still_restores(self) -> None:
        backup_dir = self.root / "backups"
        backup_dir.mkdir()
        with patch("backend.app.BACKUP_DIR", backup_dir):
            result = self.app.backup()
        path = Path(result["path"])
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["version"] = 1
        payload.pop("checksum")
        payload["tables"].pop("reading_progress")
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.app.db.execute("UPDATE library_items SET title='已修改'")
        self.app.db.commit()

        self.app.restore(path)

        title = self.app.db.execute("SELECT title FROM library_items WHERE id='comic:1'").fetchone()["title"]
        self.assertEqual(title, "测试漫画")
        self.assertIsNone(self.app.db.execute("SELECT * FROM reading_progress WHERE item_id='comic:1'").fetchone())


if __name__ == "__main__":
    unittest.main()
