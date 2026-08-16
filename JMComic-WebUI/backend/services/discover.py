from __future__ import annotations

import random
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.config import CRAWLER_PYTHON, DISCOVER_COVER_DIR, DOWNLOADS_DIR, OPTION_FILE


MIN_JM_ID = 1
MAX_JM_ID = 1_500_000


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class OnlineDiscoverService:
    """Resolve random JM IDs online; never uses the local library as a source."""

    def __init__(self, database: Any):
        self.db = database
        self.cover_dir = DISCOVER_COVER_DIR
        self.cover_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _load_client(self) -> Any:
        import sys
        crawler_src = str(CRAWLER_PYTHON.parent.parent / "src")
        if crawler_src not in sys.path:
            sys.path.insert(0, crawler_src)
        import jmcomic

        jmcomic.JmModuleConfig.disable_jm_log()
        os.environ["JM_DOWNLOAD_DIR"] = str(DOWNLOADS_DIR)
        option = jmcomic.create_option_by_file(str(OPTION_FILE))
        option.client.retry_times = 0
        option.client.postman.meta_data.timeout = 3
        return option.new_jm_client()

    def _recent_or_blocked_ids(self) -> set[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        rows = self.db.execute(
            "SELECT external_id FROM recommendations WHERE status = 'not_recommended' OR last_shown_at >= ? ORDER BY last_shown_at DESC LIMIT 120",
            (cutoff,),
        ).fetchall()
        return {str(row["external_id"]) for row in rows}

    def _cover_path(self, external_id: str) -> Path:
        return self.cover_dir / f"{external_id}.jpg"

    def _download_cover(self, client: Any, external_id: str) -> Path:
        target = self._cover_path(external_id)
        if target.is_file() and target.stat().st_size > 0:
            return target
        temporary = target.with_suffix(".tmp.jpg")
        temporary.unlink(missing_ok=True)
        client.download_album_cover(external_id, str(temporary))
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError("JM 封面下载为空")
        temporary.replace(target)
        return target

    @staticmethod
    def _tags(album: Any) -> list[str]:
        values: list[str] = []
        for group in (getattr(album, "works", []), getattr(album, "actors", []), getattr(album, "authors", []), getattr(album, "tags", [])):
            for value in group or []:
                value = str(value).strip()
                if value and value not in values:
                    values.append(value)
        return values[:8]

    def resolve_three(self) -> list[dict[str, Any]]:
        # Start with exactly three random probes, then replace invalid IDs until
        # three valid online albums are found or the bounded probe budget ends.
        blocked = self._recent_or_blocked_ids()
        random_ids: list[str] = []
        while len(random_ids) < 3:
            candidate = str(random.randint(MIN_JM_ID, MAX_JM_ID))
            if candidate not in blocked and candidate not in random_ids:
                random_ids.append(candidate)

        # The JM client is not shared between concurrent requests because the
        # crawler's internal cache/client state is mutable.
        deadline = time.monotonic() + 20
        with self._lock:
            client = self._load_client()
            results: list[dict[str, Any]] = []
            def resolve_one(external_id: str) -> dict[str, Any] | None:
                try:
                    album = client.get_album_detail(external_id)
                    self._download_cover(client, external_id)
                except Exception:
                    # A random number may not map to a JM album; simply omit it.
                    return None
                title = str(getattr(album, "name", "") or f"JM{external_id}").strip()
                tags = self._tags(album)
                now = utc_now()
                self.db.execute(
                    """INSERT INTO recommendations(external_id, title, tags_json, cover_url, status, last_shown_at, shown_count)
                    VALUES (?, ?, ?, ?, 'active', ?, 1)
                    ON CONFLICT(external_id) DO UPDATE SET title=excluded.title, tags_json=excluded.tags_json,
                    cover_url=excluded.cover_url, status=CASE WHEN recommendations.status='not_recommended' THEN 'not_recommended' ELSE 'active' END,
                    last_shown_at=excluded.last_shown_at, shown_count=recommendations.shown_count+1""",
                    (external_id, title, self.db.json(tags), f"/media/discover-cover/{external_id}", now),
                )
                return {
                    "external_id": external_id,
                    "title": title,
                    "tags": tags,
                    "cover_url": f"/media/discover-cover/{external_id}",
                    "downloaded": False,
                }

            for external_id in random_ids:
                if time.monotonic() >= deadline:
                    break
                blocked.add(external_id)
                item = resolve_one(external_id)
                if item:
                    results.append(item)

            replacement_attempts = 0
            while len(results) < 3 and replacement_attempts < 12:
                if time.monotonic() >= deadline:
                    break
                replacement_attempts += 1
                candidate = str(random.randint(MIN_JM_ID, MAX_JM_ID))
                if candidate in blocked:
                    continue
                blocked.add(candidate)
                item = resolve_one(candidate)
                if item:
                    results.append(item)
            self.db.commit()
            return results
