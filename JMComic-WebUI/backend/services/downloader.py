from __future__ import annotations

import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

from backend.config import CRAWLER_PYTHON, DOWNLOADS_DIR, OPTION_FILE
from backend.services.scanner import parse_root_name
from backend.services.download_lock import album_lock


class DownloadCancelled(RuntimeError):
    pass


CANCELLED_MESSAGE = "任务已取消，临时目录已保留"


def download_album_with_cancellation(
    download_album: Callable[..., Any],
    is_cancelled: Callable[[], bool],
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Normalize upstream worker aggregation into the WebUI cancellation state."""
    try:
        result = download_album(*args, **kwargs)
    except Exception as error:
        if is_cancelled():
            raise DownloadCancelled(CANCELLED_MESSAGE) from error
        raise
    if is_cancelled():
        raise DownloadCancelled(CANCELLED_MESSAGE)
    return result


def safe_folder_text(value: str, fallback: str) -> str:
    clean = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", " ", value or fallback)
    clean = " ".join(clean.split()).strip(".")
    return clean[:160] or fallback


def set_read_only(root: Path, os_name: str | None = None) -> None:
    current_os = os_name or os.name
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_dir():
            if current_os != "nt":
                path.chmod(0o555)
        else:
            path.chmod(0o444)
    if current_os != "nt":
        root.chmod(0o555)


class DownloaderService:
    def __init__(self, database: Any, on_scan: Callable[[set[str]], None]):
        self.db = database
        self.on_scan = on_scan
        self.lock = threading.Lock()

    def download(self, external_id: str, title: str, task_id: str, is_cancelled: Callable[[], bool], update: Callable[[float, str, int, int], None]) -> Path:
        if not CRAWLER_PYTHON.exists():
            raise RuntimeError(f"找不到 JM 下载器 Python：{CRAWLER_PYTHON}")
        with album_lock(DOWNLOADS_DIR, external_id):
            return self._download_locked(external_id, title, task_id, is_cancelled, update)

    def _download_locked(self, external_id: str, title: str, task_id: str, is_cancelled: Callable[[], bool], update: Callable[[float, str, int, int], None]) -> Path:
        existing_dirs = [path for path in DOWNLOADS_DIR.iterdir() if path.is_dir() and not path.name.startswith(".") and parse_root_name(path.name)[0] == external_id]
        if existing_dirs:
            raise RuntimeError(f"JM{external_id} 已在书库，无需重复下载；如需重新下载请先人工处理现有目录")
        candidate_title = safe_folder_text(title, f"JM{external_id}")
        part_dir = DOWNLOADS_DIR / ".incoming" / f"{external_id} {candidate_title}.part"
        part_dir.mkdir(parents=True, exist_ok=True)

        # The upstream crawler remains untouched. Its stable public API receives a
        # dynamically constructed option whose base_dir is the incoming .part folder.
        import sys
        os.environ["JM_DOWNLOAD_DIR"] = str(DOWNLOADS_DIR)
        crawler_src = str(CRAWLER_PYTHON.parent.parent / "src")
        if crawler_src not in sys.path:
            sys.path.insert(0, crawler_src)
        import jmcomic
        from jmcomic import DirRule

        option = jmcomic.create_option_by_file(str(OPTION_FILE))
        option.dir_rule = DirRule("Bd / (P{Pindex})-{Ptitle}", base_dir=str(part_dir))
        option.download.threading.photo = 1

        service = self
        expected_pages = 0

        class ProgressDownloader(jmcomic.JmDownloader):
            album_total = 0

            def before_album(self, album: Any) -> None:
                nonlocal expected_pages
                super().before_album(album)
                try:
                    self.album_total = sum(len(photo) for photo in album)
                except (TypeError, AttributeError):
                    self.album_total = 0
                expected_pages = self.album_total
                update(0, f"准备下载：{getattr(album, 'name', external_id)}", 0, self.album_total)

            def before_photo(self, photo: Any) -> None:
                super().before_photo(photo)
                update(0, f"章节：{getattr(photo, 'name', '')}", 0, self.album_total)

            def before_image(self, image: Any, img_save_path: str) -> None:
                if is_cancelled():
                    raise DownloadCancelled(CANCELLED_MESSAGE)
                super().before_image(image, img_save_path)
                cached = bool(getattr(image, "exists", False) and getattr(image, "cache", False))
                update(0, Path(img_save_path).name, 1 if cached else 0, 0)

            def after_image(self, image: Any, img_save_path: str) -> None:
                super().after_image(image, img_save_path)
                if not bool(getattr(image, "exists", False) and getattr(image, "cache", False)):
                    update(0, Path(img_save_path).name, 1, 0)

            def after_album(self, album: Any) -> None:
                super().after_album(album)
                update(1, "下载完成，正在检查目录", 0, self.album_total)

        jmcomic.JmModuleConfig.disable_jm_log()
        download_album_with_cancellation(
            jmcomic.download_album,
            is_cancelled,
            external_id,
            option=option,
            downloader=ProgressDownloader,
            check_exception=True,
        )

        image_files = [path for path in part_dir.rglob("*") if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}]
        if not image_files:
            raise RuntimeError("下载完成但临时目录没有图片，未进入正式书库")
        try:
            from PIL import Image

            for image_path in image_files:
                with Image.open(image_path) as image:
                    image.verify()
        except ImportError as error:
            raise RuntimeError("缺少 Pillow，无法验证下载图片完整性") from error
        except Exception as error:
            raise RuntimeError(f"下载图片无法解码：{error}") from error
        if expected_pages and len(image_files) != expected_pages:
            raise RuntimeError(f"下载页数校验失败：预期 {expected_pages} 张，实际 {len(image_files)} 张")
        final_dir = DOWNLOADS_DIR / f"{external_id} {candidate_title}"
        if final_dir.exists():
            raise RuntimeError(f"JM{external_id} 正式目录已存在，临时目录已保留待人工处理：{part_dir.name}")
        # Move first, then lock: .incoming carries com.apple.macl on this machine,
        # which refuses to rename a read-only (0555) entry out of it (EACCES).
        os.replace(part_dir, final_dir)
        set_read_only(final_dir)
        self.on_scan({final_dir.name})
        return final_dir
