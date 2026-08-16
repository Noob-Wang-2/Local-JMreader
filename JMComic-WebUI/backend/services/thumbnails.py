from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Any

from backend.config import CRAWLER_PYTHON, THUMBNAIL_DIR


class ThumbnailService:
    """Keep generated cover thumbnails outside the read-only library."""

    def __init__(self, cache_dir: Path = THUMBNAIL_DIR):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._pil: Any | None = None
        try:
            from PIL import Image
            self._pil = Image
        except ImportError:
            self._pil = None

    @staticmethod
    def source_version(source: Path) -> str:
        digest = hashlib.sha256()
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()[:24]

    def cache_path(self, item_id: str, version: str | int) -> Path:
        digest = hashlib.sha256(f"{item_id}:{version}".encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{digest}.jpg"

    def validate_image(self, path: Path) -> None:
        if self._pil is None:
            if path.stat().st_size <= 0:
                raise ValueError("空文件")
            return
        with self._pil.open(path) as image:
            image.verify()

    def ensure_thumbnail(self, item_id: str, source: Path, version: str | int) -> Path:
        target = self.cache_path(item_id, version)
        if target.exists() and target.stat().st_size > 0:
            return target
        temp = target.with_suffix(".tmp.jpg")
        temp.unlink(missing_ok=True)
        if self._pil is not None:
            with self._pil.open(source) as image:
                image = image.convert("RGB")
                image.thumbnail((420, 560), self._pil.Resampling.LANCZOS)
                image.save(temp, "JPEG", quality=86, optimize=True)
        else:
            # Pillow is part of the deployed JM environment. This fallback makes the
            # missing optional imaging dependency visible instead of serving originals.
            raise RuntimeError(f"缺少 Pillow，无法为 {source.name} 生成缩略图；请使用 {CRAWLER_PYTHON}")
        temp.replace(target)
        return target

    @staticmethod
    def mime_type(path: Path) -> str:
        return {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff"}.get(path.suffix.lower(), "application/octet-stream")
