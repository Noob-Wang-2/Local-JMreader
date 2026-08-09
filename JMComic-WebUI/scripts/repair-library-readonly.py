#!/usr/bin/env python3
"""Review or apply read-only permissions to completed formal library folders.

This script never touches downloads/.incoming, never moves files, and never
deletes content. It is deliberately dry-run by default; pass --apply after
reviewing the count when repairing an existing library.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


def formal_files(downloads: Path) -> list[Path]:
    files: list[Path] = []
    for root in sorted(downloads.iterdir(), key=lambda item: item.name.casefold()):
        if not root.is_dir() or root.name.startswith("."):
            continue
        files.extend(path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS)
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description="检查或修复正式漫画媒体的只读权限")
    parser.add_argument("--downloads", type=Path, default=Path(__file__).resolve().parents[2] / "downloads")
    parser.add_argument("--apply", action="store_true", help="实际修改权限；默认只报告")
    args = parser.parse_args()
    downloads = args.downloads.resolve()
    if not downloads.is_dir():
        parser.error(f"找不到 downloads 目录：{downloads}")
    files = formal_files(downloads)
    writable = [path for path in files if path.stat().st_mode & 0o222]
    print(f"正式媒体文件：{len(files)}；仍可写：{len(writable)}")
    if not args.apply:
        print("预览模式，未修改任何文件。确认目标后加 --apply 执行只读修复。")
        return 0
    changed = 0
    for path in files:
        if path.stat().st_mode & 0o222:
            path.chmod(0o444)
            changed += 1
    if os.name != "nt":
        for root in sorted(downloads.iterdir(), key=lambda item: item.name.casefold()):
            if root.is_dir() and not root.name.startswith("."):
                for directory in sorted((path for path in root.rglob("*") if path.is_dir()), key=lambda item: len(item.parts), reverse=True):
                    directory.chmod(0o555)
                root.chmod(0o555)
    detail = "文件已设为只读；Windows 目录本身仍可写" if os.name == "nt" else "正式媒体目录已设为只读"
    print(f"已修复 {changed} 个文件；{detail}。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
