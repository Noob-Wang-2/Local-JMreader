from __future__ import annotations

import sys
from pathlib import Path


def reveal_command(path: Path, platform: str | None = None) -> list[str]:
    """Build the native command that reveals a file in its file manager."""
    current = platform or sys.platform
    if current == "win32":
        return ["explorer.exe", f"/select,{path}"]
    if current == "darwin":
        return ["open", "-R", str(path)]
    return ["xdg-open", str(path.parent)]


def venv_python_path(project: Path, platform: str | None = None) -> Path:
    current = platform or sys.platform
    if current == "win32":
        return project / ".venv" / "Scripts" / "python.exe"
    return project / ".venv" / "bin" / "python"
