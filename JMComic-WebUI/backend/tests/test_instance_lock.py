from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.services.instance_lock import DataDirectoryLock, InstanceAlreadyRunning


class InstanceLockTests(unittest.TestCase):
    def test_only_one_process_can_hold_a_data_directory_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "webui.lock"
            first = DataDirectoryLock(path, "pid=first")
            second = DataDirectoryLock(path, "pid=second")
            first.acquire()
            try:
                with self.assertRaises(InstanceAlreadyRunning):
                    second.acquire()
            finally:
                first.release()

            second.acquire()
            second.release()


if __name__ == "__main__":
    unittest.main()
