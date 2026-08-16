from __future__ import annotations

import os
from pathlib import Path


class InstanceAlreadyRunning(RuntimeError):
    def __init__(self, path: Path):
        self.path = path
        try:
            details = path.read_text(encoding="utf-8").strip()
        except OSError:
            details = "已有实例持有数据目录锁"
        super().__init__(details or "已有实例持有数据目录锁")


class DataDirectoryLock:
    """Keep one WebUI process per data directory across ports and platforms."""

    def __init__(self, path: Path, details: str):
        self.path = path
        self.details = details
        self.handle = None
        self.locked = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+")
        try:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                self.handle.write("0")
                self.handle.flush()
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError) as error:
            self.handle.close()
            self.handle = None
            raise InstanceAlreadyRunning(self.path) from error
        self.locked = True
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(self.details + "\n")
        self.handle.flush()

    def release(self) -> None:
        if not self.handle:
            return
        if self.locked:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                try:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()
        self.handle = None
        self.locked = False
