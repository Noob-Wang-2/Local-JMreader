from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from backend.services import exporter
from backend.services.downloader import set_read_only


class PlatformSupportTests(unittest.TestCase):
    def test_windows_does_not_select_bundled_macos_7zz(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            webui = Path(temp)
            bundled = webui / "bin" / "7zz"
            bundled.parent.mkdir()
            bundled.write_bytes(bytes.fromhex("cafebabe00000002"))
            with (
                patch("backend.services.exporter.WEBUI_DIR", webui),
                patch("backend.services.exporter.shutil.which", return_value=None),
            ):
                self.assertIsNone(exporter.find_7z(os_name="nt"))

    def test_reveal_command_is_platform_specific(self) -> None:
        from backend.platform_support import reveal_command, venv_python_path

        target = Path(r"C:\library\123 comic\001.jpg")
        self.assertEqual(reveal_command(target, platform="win32"), ["explorer.exe", f"/select,{target}"])
        self.assertEqual(reveal_command(target, platform="darwin"), ["open", "-R", str(target)])
        self.assertEqual(reveal_command(target, platform="linux"), ["xdg-open", str(target.parent)])
        crawler = Path(r"C:\project\crawler")
        self.assertEqual(venv_python_path(crawler, platform="win32"), crawler / ".venv" / "Scripts" / "python.exe")
        self.assertEqual(venv_python_path(crawler, platform="linux"), crawler / ".venv" / "bin" / "python")

    def test_windows_read_only_marks_files_without_claiming_directories_are_locked(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "comic"
            chapter = root / "chapter"
            chapter.mkdir(parents=True)
            image = chapter / "001.jpg"
            image.write_bytes(b"image")
            with patch.object(Path, "chmod") as chmod:
                set_read_only(root, os_name="nt")
            self.assertEqual(chmod.call_args_list, [call(0o444)])


if __name__ == "__main__":
    unittest.main()
