from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class AlbumLockError(RuntimeError):
    """Another process is already downloading this JM album."""


@contextmanager
def album_lock(base_dir: Path, external_id: str) -> Iterator[None]:
    """Hold a cross-process lock for one JM id without deleting any partial data."""
    lock_dir = base_dir / ".incoming" / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{external_id}.lock"
    handle = lock_path.open("a+")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            handle.write("0")
            handle.flush()
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise AlbumLockError(f"JM{external_id} 已有其他下载任务正在处理") from error
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise AlbumLockError(f"JM{external_id} 已有其他下载任务正在处理") from error
        locked = True
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()}\n")
        handle.flush()
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
