from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from continuous_comic.processor import discover_chapters, process_library


class ContinuousComicTests(unittest.TestCase):
    def _image(self, path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color).save(path)

    def test_discovers_chapters_and_pages_in_natural_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "comic"
            self._image(root / "(P10)-十" / "00001.png", (4, 3), (10, 10, 10))
            self._image(root / "(P2)-二" / "00002.png", (4, 3), (20, 20, 20))
            self._image(root / "(P2)-二" / "00001.png", (4, 3), (30, 30, 30))
            self._image(root / "(P1)-一" / "00001.png", (4, 3), (40, 40, 40))

            chapters = discover_chapters(root)
            self.assertEqual([chapter.chapter_id for chapter in chapters], ["(P1)-一", "(P2)-二", "(P10)-十"])
            self.assertEqual([path.name for path in chapters[1].files], ["00001.png", "00002.png"])

    def test_streams_vertical_content_into_fixed_height_slices(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "comic"
            output = root / "output"
            self._image(source / "(P1)-一" / "00001.png", (4, 200), (255, 0, 0))
            self._image(source / "(P1)-一" / "00002.png", (4, 200), (0, 0, 255))

            result = process_library(source, output, target_height=256, output_format="png")
            chapter = result.chapters[0]
            self.assertEqual(chapter.source_images, 2)
            self.assertEqual(chapter.output_images, 2)
            self.assertEqual(chapter.normalized_total_height, 400)

            first = output / "(P1)-一" / "00001.png"
            second = output / "(P1)-一" / "00002.png"
            with Image.open(first) as image:
                self.assertEqual(image.size, (4, 256))
                self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
                self.assertEqual(image.getpixel((0, 255)), (0, 0, 255))
            with Image.open(second) as image:
                self.assertEqual(image.size, (4, 144))
                self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))

            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["summary"]["source_images"], 2)
            self.assertEqual(manifest["summary"]["output_images"], 2)
            self.assertTrue((output / "处理报告.md").is_file())


if __name__ == "__main__":
    unittest.main()
