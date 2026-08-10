from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from backend.database import Database
from backend.services.discover import MAX_JM_ID, MIN_JM_ID, OnlineDiscoverService


class FakeAlbum:
    name = "在线候选"
    works = ["作品"]
    actors = ["角色"]
    authors = ["作者"]
    tags = ["标签"]


class FakeClient:
    def get_album_detail(self, external_id: str) -> FakeAlbum:
        return FakeAlbum()

    def download_album_cover(self, external_id: str, path: str) -> None:
        Image.new("RGB", (40, 60), (216, 84, 67)).save(path, "JPEG")


class DiscoverTests(unittest.TestCase):
    def test_resolves_three_online_candidates_without_local_library(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            database = Database(Path(temp) / "library.db")
            service = OnlineDiscoverService(database)
            service.cover_dir = Path(temp) / "discover-covers"
            service.cover_dir.mkdir()
            service._load_client = lambda: FakeClient()
            results = service.resolve_three()

            self.assertEqual(len(results), 3)
            self.assertTrue(all(MIN_JM_ID <= int(item["external_id"]) <= MAX_JM_ID for item in results))
            self.assertTrue(all(item["cover_url"].startswith("/media/discover-cover/") for item in results))
            self.assertEqual(database.execute("SELECT COUNT(*) FROM library_items").fetchone()[0], 0)
            self.assertEqual(database.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0], 3)
            self.assertEqual(len(list(service.cover_dir.glob("*.jpg"))), 3)
            database.close()

