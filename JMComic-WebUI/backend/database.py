from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS library_items (
    id TEXT PRIMARY KEY,
    media_type TEXT NOT NULL DEFAULT 'comic',
    external_id TEXT,
    title TEXT NOT NULL,
    root_relpath TEXT NOT NULL UNIQUE,
    cover_relpath TEXT,
    cover_page_index INTEGER,
    cover_source TEXT NOT NULL DEFAULT 'auto' CHECK (cover_source IN ('auto', 'manual')),
    cover_updated_at TEXT,
    added_at TEXT NOT NULL,
    modified_ns INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT NOT NULL DEFAULT '',
    page_count INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    cover_fingerprint TEXT NOT NULL DEFAULT '',
    author_text TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    issues_json TEXT NOT NULL DEFAULT '[]',
    hidden INTEGER NOT NULL DEFAULT 0,
    issue_ignored INTEGER NOT NULL DEFAULT 0,
    missing_count INTEGER NOT NULL DEFAULT 0,
    missing_at TEXT,
    rating INTEGER NOT NULL DEFAULT 0 CHECK (rating BETWEEN 0 AND 6),
    note TEXT NOT NULL DEFAULT '',
    reading_layout TEXT NOT NULL DEFAULT 'paged' CHECK (reading_layout IN ('paged', 'vertical')),
    reading_layout_source TEXT NOT NULL DEFAULT 'auto' CHECK (reading_layout_source IN ('auto', 'manual')),
    reading_layout_locked INTEGER NOT NULL DEFAULT 0 CHECK (reading_layout_locked IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    item_id TEXT NOT NULL REFERENCES library_items(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    relpath TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (item_id, page_index)
);

CREATE TABLE IF NOT EXISTS reading_progress (
    item_id TEXT PRIMARY KEY REFERENCES library_items(id) ON DELETE CASCADE,
    layout TEXT NOT NULL CHECK (layout IN ('paged', 'vertical')),
    book_id TEXT NOT NULL DEFAULT '',
    page_index INTEGER NOT NULL DEFAULT 0,
    anchor_offset REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'topic',
    source TEXT NOT NULL DEFAULT 'auto',
    status TEXT NOT NULL DEFAULT 'confirmed',
    UNIQUE(canonical_name, kind)
);

CREATE TABLE IF NOT EXISTS item_tags (
    item_id TEXT NOT NULL REFERENCES library_items(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'auto',
    locked INTEGER NOT NULL DEFAULT 0,
    confidence REAL,
    PRIMARY KEY (item_id, tag_id)
);

CREATE TABLE IF NOT EXISTS aliases (
    alias TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'topic'
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    current_file TEXT NOT NULL DEFAULT '',
    processed INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    params_json TEXT NOT NULL DEFAULT '{}',
    artifact_path TEXT,
    error TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS recommendations (
    external_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    cover_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    last_shown_at TEXT,
    shown_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_type TEXT NOT NULL,
    item_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    undone_at TEXT
);

CREATE TABLE IF NOT EXISTS title_import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_count INTEGER NOT NULL DEFAULT 0,
    unchanged_count INTEGER NOT NULL DEFAULT 0,
    blank_count INTEGER NOT NULL DEFAULT 0,
    unmatched_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    format_error_count INTEGER NOT NULL DEFAULT 0,
    backup_path TEXT
);

CREATE TABLE IF NOT EXISTS paired_devices (
    device_id TEXT PRIMARY KEY,
    device_name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    pairing_code TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS library_fts USING fts5(
    item_id UNINDEXED,
    content
);

CREATE INDEX IF NOT EXISTS idx_items_hidden ON library_items(hidden);
CREATE INDEX IF NOT EXISTS idx_items_modified ON library_items(modified_ns);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_item_tags_tag ON item_tags(tag_id);
CREATE INDEX IF NOT EXISTS idx_paired_devices_token ON paired_devices(token_hash);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self.initialize()

    def connection(self) -> sqlite3.Connection:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, check_same_thread=False)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            self._local.connection = connection
        return connection

    def initialize(self) -> None:
        with self._init_lock:
            connection = self.connection()
            connection.executescript(SCHEMA)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(library_items)").fetchall()}
            migrations = {
                "fingerprint": "ALTER TABLE library_items ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''",
                "source_title": "ALTER TABLE library_items ADD COLUMN source_title TEXT NOT NULL DEFAULT ''",
                "display_title": "ALTER TABLE library_items ADD COLUMN display_title TEXT NOT NULL DEFAULT ''",
                "display_title_source": "ALTER TABLE library_items ADD COLUMN display_title_source TEXT NOT NULL DEFAULT 'original'",
                "display_title_updated_at": "ALTER TABLE library_items ADD COLUMN display_title_updated_at TEXT",
                "reading_direction": "ALTER TABLE library_items ADD COLUMN reading_direction TEXT NOT NULL DEFAULT 'inherit' CHECK (reading_direction IN ('inherit', 'ltr', 'rtl'))",
                "spread_cover_single": "ALTER TABLE library_items ADD COLUMN spread_cover_single INTEGER NOT NULL DEFAULT 1 CHECK (spread_cover_single IN (0, 1))",
                "reading_layout": "ALTER TABLE library_items ADD COLUMN reading_layout TEXT NOT NULL DEFAULT 'paged' CHECK (reading_layout IN ('paged', 'vertical'))",
                "reading_layout_source": "ALTER TABLE library_items ADD COLUMN reading_layout_source TEXT NOT NULL DEFAULT 'auto' CHECK (reading_layout_source IN ('auto', 'manual'))",
                "reading_layout_locked": "ALTER TABLE library_items ADD COLUMN reading_layout_locked INTEGER NOT NULL DEFAULT 0 CHECK (reading_layout_locked IN (0, 1))",
                "cover_fingerprint": "ALTER TABLE library_items ADD COLUMN cover_fingerprint TEXT NOT NULL DEFAULT ''",
                "cover_page_index": "ALTER TABLE library_items ADD COLUMN cover_page_index INTEGER",
                "cover_source": "ALTER TABLE library_items ADD COLUMN cover_source TEXT NOT NULL DEFAULT 'auto' CHECK (cover_source IN ('auto', 'manual'))",
                "cover_updated_at": "ALTER TABLE library_items ADD COLUMN cover_updated_at TEXT",
                "missing_count": "ALTER TABLE library_items ADD COLUMN missing_count INTEGER NOT NULL DEFAULT 0",
                "missing_at": "ALTER TABLE library_items ADD COLUMN missing_at TEXT",
            }
            for name, statement in migrations.items():
                if name not in columns:
                    connection.execute(statement)
            device_columns = {row["name"] for row in connection.execute("PRAGMA table_info(paired_devices)").fetchall()}
            if "pairing_code" not in device_columns:
                connection.execute("ALTER TABLE paired_devices ADD COLUMN pairing_code TEXT")
            connection.execute("UPDATE library_items SET source_title = title WHERE source_title = ''")
            connection.execute("UPDATE library_items SET display_title_source = 'original' WHERE display_title = '' OR display_title_source = ''")
            connection.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('default_reading_direction', 'rtl')")
            connection.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('max_paired_devices', '2')")
            connection.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '7')")
            connection.execute("UPDATE meta SET value = '7' WHERE key = 'schema_version' AND CAST(value AS INTEGER) < 7")
            connection.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connection()
        try:
            connection.execute("BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        return self.connection().execute(sql, params)

    def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        self.connection().executemany(sql, rows)

    def commit(self) -> None:
        self.connection().commit()

    def close(self) -> None:
        """Close the connection owned by the current thread.

        SQLite connections are thread-local in this application.  Request and
        worker threads must therefore close their own connection when their
        work finishes, especially on Windows where an open handle prevents the
        database file from being moved or removed.
        """
        connection = getattr(self._local, "connection", None)
        if connection is None:
            return
        try:
            connection.close()
        finally:
            del self._local.connection

    @staticmethod
    def json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
