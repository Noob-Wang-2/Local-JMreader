from __future__ import annotations

import unittest

from backend.services.downloader import DownloadCancelled, download_album_with_cancellation


class DownloaderCancellationTests(unittest.TestCase):
    def test_upstream_exception_becomes_cancelled_when_cancelled(self) -> None:
        def failing_download(*args, **kwargs):
            raise RuntimeError("上游线程汇总失败")

        with self.assertRaises(DownloadCancelled) as context:
            download_album_with_cancellation(failing_download, lambda: True, "357")
        self.assertIn("临时目录已保留", str(context.exception))

    def test_non_cancelled_upstream_exception_is_preserved(self) -> None:
        error = RuntimeError("真实下载错误")

        def failing_download(*args, **kwargs):
            raise error

        with self.assertRaises(RuntimeError) as context:
            download_album_with_cancellation(failing_download, lambda: False, "357")
        self.assertIs(context.exception, error)


if __name__ == "__main__":
    unittest.main()
