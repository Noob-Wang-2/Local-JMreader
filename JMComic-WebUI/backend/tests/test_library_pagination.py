from __future__ import annotations

import tempfile
import unittest
import sqlite3
from pathlib import Path

from backend.app import App, LIBRARY_PAGE_SIZE
from backend.database import Database


class LibraryPaginationTests(unittest.TestCase):
    def make_app(self, root: Path, item_count: int) -> App:
        app = App.__new__(App)
        app.db = Database(root / "library.db")
        for index in range(item_count):
            app.db.execute(
                "INSERT INTO library_items(id, external_id, title, root_relpath, added_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"comic:{index}",
                    str(index),
                    f"漫画 {index}",
                    f"{index} 漫画 {index}",
                    "2026-08-07T00:00:00Z",
                    "2026-08-07T00:00:00Z",
                    "2026-08-07T00:00:00Z",
                ),
            )
        app.db.commit()
        return app

    def test_library_honors_responsive_page_sizes_and_defaults_to_36(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = self.make_app(Path(temp), LIBRARY_PAGE_SIZE + 1)
            default = app.list_library({"view": ["library"], "page": ["0"]})

            self.assertEqual(default["limit"], LIBRARY_PAGE_SIZE)
            self.assertEqual(len(default["items"]), LIBRARY_PAGE_SIZE)
            self.assertEqual(default["pages"], 2)

            for requested in (15, 16, 35):
                first = app.list_library({"view": ["library"], "page": ["0"], "limit": [str(requested)]})
                self.assertEqual(first["limit"], requested)
                self.assertEqual(len(first["items"]), requested)
            app.db.close()

    def test_new_database_defaults_to_right_to_left_reading(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            database = Database(Path(temp) / "library.db")
            row = database.execute("SELECT value FROM meta WHERE key='default_reading_direction'").fetchone()
            self.assertEqual(row["value"], "rtl")
            database.close()

    def test_schema_three_database_migrates_to_layout_and_progress_schema(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "library.db"
            connection = sqlite3.connect(path)
            connection.executescript("""
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta(key, value) VALUES ('schema_version', '3');
                CREATE TABLE library_items (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, root_relpath TEXT NOT NULL UNIQUE,
                    hidden INTEGER NOT NULL DEFAULT 0, modified_ns INTEGER NOT NULL DEFAULT 0,
                    added_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
            """)
            connection.commit()
            connection.close()
            database = Database(path)
            columns = {row["name"] for row in database.execute("PRAGMA table_info(library_items)").fetchall()}
            self.assertTrue({"reading_layout", "reading_layout_source", "reading_layout_locked"}.issubset(columns))
            self.assertIsNotNone(database.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='reading_progress'").fetchone())
            self.assertEqual(database.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"], "7")
            database.close()

    def test_schema_five_device_table_migrates_without_losing_records(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "library.db"
            connection = sqlite3.connect(path)
            connection.executescript("""
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta(key, value) VALUES ('schema_version', '5');
                CREATE TABLE paired_devices (
                    device_id TEXT PRIMARY KEY, device_name TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL, revoked_at TEXT
                );
                INSERT INTO paired_devices(device_id, device_name, token_hash, created_at, last_seen_at)
                VALUES ('legacy', '旧 iPad', 'digest', 'created', 'seen');
            """)
            connection.commit()
            connection.close()

            database = Database(path)
            columns = {row["name"] for row in database.execute("PRAGMA table_info(paired_devices)").fetchall()}
            row = database.execute("SELECT device_name, pairing_code FROM paired_devices WHERE device_id='legacy'").fetchone()
            self.assertIn("pairing_code", columns)
            self.assertEqual(row["device_name"], "旧 iPad")
            self.assertIsNone(row["pairing_code"])
            self.assertEqual(database.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"], "7")
            database.close()

    def test_layout_defaults_and_progress_cascade(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            database = Database(Path(temp) / "library.db")
            database.execute("INSERT INTO library_items(id, title, root_relpath, added_at, created_at, updated_at) VALUES ('comic:progress', '测试', '测试', 'now', 'now', 'now')")
            database.execute("INSERT INTO pages(item_id, page_index, relpath) VALUES ('comic:progress', 0, '测试/P1/00001.png')")
            database.execute("INSERT INTO reading_progress(item_id, layout, book_id, page_index, anchor_offset, updated_at) VALUES ('comic:progress', 'vertical', 'P1', 0, .2, 'now')")
            database.commit()
            item = database.execute("SELECT reading_layout, reading_layout_source, reading_layout_locked FROM library_items WHERE id='comic:progress'").fetchone()
            self.assertEqual((item["reading_layout"], item["reading_layout_source"], item["reading_layout_locked"]), ("paged", "auto", 0))
            database.execute("DELETE FROM library_items WHERE id='comic:progress'")
            database.commit()
            self.assertIsNone(database.execute("SELECT * FROM reading_progress WHERE item_id='comic:progress'").fetchone())
            database.close()


if __name__ == "__main__":
    unittest.main()
