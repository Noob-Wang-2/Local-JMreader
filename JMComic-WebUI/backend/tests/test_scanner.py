from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from backend.database import Database
from backend.services.scanner import ScanCancelled, Scanner, parse_root_name
from backend.services.thumbnails import ThumbnailService


class ScannerTests(unittest.TestCase):
    def test_parse_root_name(self) -> None:
        self.assertEqual(parse_root_name("1426472 漫画名称"), ("1426472", "漫画名称"))
        self.assertEqual(parse_root_name("not-a-jm-folder"), (None, "not-a-jm-folder"))

    def test_scan_preserves_manual_state_and_builds_thumbnail(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            downloads = root / "downloads"
            comic = downloads / "123 漫画名称" / "(P1)-章节"
            comic.mkdir(parents=True)
            image_path = comic / "00001.png"
            Image.new("RGB", (320, 480), (220, 80, 70)).save(image_path)
            database = Database(root / "library.db")
            thumbnails = ThumbnailService(root / "thumbs")
            scanner = Scanner(database, downloads, thumbnails)

            result = scanner.scan()
            self.assertEqual(result["added"], 1)
            item = database.execute("SELECT * FROM library_items WHERE external_id='123'").fetchone()
            self.assertEqual(item["page_count"], 1)
            self.assertTrue(any((root / "thumbs").glob("*.jpg")))

            database.execute("UPDATE library_items SET note='要重读', rating=6, hidden=1 WHERE id=?", (item["id"],))
            database.commit()
            scanner.scan()
            item_after = database.execute("SELECT note, rating, hidden FROM library_items WHERE id=?", (item["id"],)).fetchone()
            self.assertEqual(item_after["note"], "要重读")
            self.assertEqual(item_after["rating"], 6)
            self.assertEqual(item_after["hidden"], 1)
            database.close()

    def test_empty_directory_is_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            downloads = Path(temp) / "downloads"
            (downloads / "456 空漫画" / "(P1)-空章节").mkdir(parents=True)
            database = Database(Path(temp) / "library.db")
            scanner = Scanner(database, downloads)
            scanner.scan()
            row = database.execute("SELECT issues_json FROM library_items WHERE external_id='456'").fetchone()
            self.assertIn("empty_comic", row["issues_json"])
            database.close()

    def test_scan_can_be_cancelled_while_fingerprinting_a_large_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            comic = root / "downloads" / "654 取消测试" / "(P1)-章节"
            comic.mkdir(parents=True)
            for index in range(4):
                Image.new("RGB", (20, 20), (index * 20, 80, 140)).save(comic / f"{index:05}.png")
            database = Database(root / "library.db")
            checks = 0

            def is_cancelled() -> bool:
                nonlocal checks
                checks += 1
                return checks >= 3

            with self.assertRaises(ScanCancelled):
                Scanner(database, root / "downloads").scan(is_cancelled=is_cancelled)
            self.assertIsNone(database.execute("SELECT id FROM library_items WHERE external_id='654'").fetchone())
            database.close()

    def test_internal_file_change_updates_fingerprint_without_root_mtime_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            downloads = root / "downloads"
            comic = downloads / "789 指纹测试" / "(P1)-章节"
            comic.mkdir(parents=True)
            image_path = comic / "00001.png"
            Image.new("RGB", (320, 480), (220, 80, 70)).save(image_path)
            database = Database(root / "library.db")
            scanner = Scanner(database, downloads)

            first = scanner.scan()
            self.assertEqual(first["added"], 1)
            second = scanner.scan()
            self.assertEqual(second["changed"], 0)
            Image.new("RGB", (320, 480), (40, 120, 180)).save(image_path)
            third = scanner.scan()
            self.assertEqual(third["changed"], 1)
            self.assertTrue(database.execute("SELECT fingerprint FROM library_items WHERE external_id='789'").fetchone()["fingerprint"])
            database.close()

    def test_pages_sort_by_chapter_then_page_number(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            downloads = root / "downloads"
            comic = downloads / "1081229 连续条漫"
            for chapter, filenames in {
                "(P10)-第10话": ("00001.png",),
                "(P2)-第2话": ("00002.png", "00001.png"),
                "(P1)-第1话": ("00002.png", "00001.png"),
            }.items():
                chapter_dir = comic / chapter
                chapter_dir.mkdir(parents=True)
                for filename in filenames:
                    Image.new("RGB", (20, 20), (30, 80, 140)).save(chapter_dir / filename)

            database = Database(root / "library.db")
            Scanner(database, downloads).scan()
            item_id = database.execute("SELECT id FROM library_items WHERE external_id='1081229'").fetchone()["id"]
            relpaths = [
                row["relpath"]
                for row in database.execute("SELECT relpath FROM pages WHERE item_id=? ORDER BY page_index", (item_id,)).fetchall()
            ]
            self.assertEqual(
                [Path(value).parts[-2:] for value in relpaths],
                [
                    ("(P1)-第1话", "00001.png"),
                    ("(P1)-第1话", "00002.png"),
                    ("(P2)-第2话", "00001.png"),
                    ("(P2)-第2话", "00002.png"),
                    ("(P10)-第10话", "00001.png"),
                ],
            )
            database.close()

    def test_scan_preserves_display_title_and_reading_settings(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            downloads = root / "downloads"
            comic = downloads / "321 原始标题" / "(P1)-章节"
            comic.mkdir(parents=True)
            image_path = comic / "00001.png"
            Image.new("RGB", (320, 480), (30, 80, 140)).save(image_path)
            database = Database(root / "library.db")
            scanner = Scanner(database, downloads)
            scanner.scan()
            item = database.execute("SELECT id FROM library_items WHERE external_id='321'").fetchone()
            database.execute(
                "UPDATE library_items SET display_title='中文显示名', display_title_source='manual', reading_direction='rtl', spread_cover_single=0, reading_layout='vertical', reading_layout_source='manual', reading_layout_locked=1 WHERE id=?",
                (item["id"],),
            )
            database.commit()
            Image.new("RGB", (320, 480), (150, 40, 70)).save(image_path)
            scanner.scan()
            saved = database.execute("SELECT source_title, display_title, display_title_source, reading_direction, spread_cover_single, reading_layout, reading_layout_source, reading_layout_locked FROM library_items WHERE id=?", (item["id"],)).fetchone()
            self.assertEqual(saved["source_title"], "原始标题")
            self.assertEqual(saved["display_title"], "中文显示名")
            self.assertEqual(saved["display_title_source"], "manual")
            self.assertEqual(saved["reading_direction"], "rtl")
            self.assertEqual(saved["spread_cover_single"], 0)
            self.assertEqual(saved["reading_layout"], "vertical")
            self.assertEqual(saved["reading_layout_source"], "manual")
            self.assertEqual(saved["reading_layout_locked"], 1)
            database.close()
