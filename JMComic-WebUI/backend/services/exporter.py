from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Callable

from backend.config import WEBUI_DIR


class ExportError(RuntimeError):
    pass


def find_7z(os_name: str | None = None) -> str | None:
    current_os = os_name or os.name
    commands = ("7z.exe", "7zz.exe", "7z", "7zz") if current_os == "nt" else ("7z", "7zz")
    for command in commands:
        found = shutil.which(command)
        if found:
            return found
    candidates = (
        (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "7-Zip" / "7z.exe",
        )
        if current_os == "nt"
        else (WEBUI_DIR / "bin/7zz", Path("/opt/homebrew/bin/7zz"), Path("/usr/local/bin/7zz"))
    )
    for candidate in candidates:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def export_7z(
    item_paths: list[tuple[str, Path]],
    destination: Path,
    is_cancelled: Callable[[], bool],
    update: Callable[[float, str], None],
) -> None:
    command = find_7z()
    if not command:
        raise ExportError("系统未找到 7z/7zz。请安装 7-Zip 命令行工具后重试；本任务不会静默改用 ZIP。")
    if not item_paths:
        raise ExportError("没有可导出的漫画")
    destination.parent.mkdir(parents=True, exist_ok=True)
    estimated = sum(
        child.stat().st_size
        for _, path in item_paths
        if path.exists()
        for child in path.rglob("*")
        if child.is_file()
    )
    free_bytes = shutil.disk_usage(destination.parent).free
    if free_bytes < max(100 * 1024 * 1024, int(estimated * 1.1)):
        raise ExportError(f"磁盘空间不足：至少需要约 {estimated * 1.1 / 1024 / 1024:.0f} MB，可用 {free_bytes / 1024 / 1024:.0f} MB")

    relative_items = [name for name, _ in item_paths]
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
    temporary.unlink(missing_ok=True)
    process = subprocess.Popen(
        [command, "a", "-t7z", "-mx=5", "-bsp1", str(temporary), *relative_items],
        cwd=item_paths[0][1].parent if item_paths else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
    )
    try:
        for line in process.stdout or []:
            if is_cancelled():
                process.terminate()
                process.wait(timeout=5)
                temporary.unlink(missing_ok=True)
                raise ExportError("任务已取消")
            match = re.search(r"(\d{1,3})%", line)
            if match:
                update(min(int(match.group(1)) / 100, 1), line.strip()[:180])
            elif line.strip():
                update(0, line.strip()[:180])
        result = process.wait()
        if result != 0:
            raise ExportError(f"7z 退出码 {result}")
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise ExportError("7z 未生成有效归档")
        os.replace(temporary, destination)
        update(1, destination.name)
    except Exception:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        temporary.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        raise
