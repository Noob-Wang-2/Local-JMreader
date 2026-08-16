#!/usr/bin/env python3

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import time
import urllib.request
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
OPTION_FILE = PROJECT_DIR / "option.yml"
DOWNLOAD_DIR = PROJECT_DIR / "downloads"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
PROGRESS_OUTPUT_LOCK = threading.Lock()

WEBUI_DIR = PROJECT_DIR / "JMComic-WebUI"
if str(WEBUI_DIR) not in sys.path:
    sys.path.insert(0, str(WEBUI_DIR))
from backend.services.download_lock import album_lock, AlbumLockError


def safe_folder_text(value: str, fallback: str) -> str:
    clean = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", " ", value or fallback)
    clean = " ".join(clean.split()).strip(".")
    return clean[:160] or fallback


def existing_final_dir(album_id: str) -> Path | None:
    if not DOWNLOAD_DIR.is_dir():
        return None
    for path in DOWNLOAD_DIR.iterdir():
        if path.is_dir() and not path.name.startswith(".") and re.match(rf"^{re.escape(album_id)}(?:\s|$)", path.name):
            return path
    return None


def validate_images(root: Path) -> list[Path]:
    images = sorted(path for path in root.rglob("*") if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS)
    if not images:
        raise RuntimeError("临时目录中没有图片")
    try:
        from PIL import Image
        for image_path in images:
            with Image.open(image_path) as image:
                image.verify()
    except ImportError:
        pass
    return images


def set_read_only(root: Path) -> None:
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_file():
            path.chmod(0o444)
        elif os.name != "nt":
            path.chmod(0o555)
    if os.name != "nt":
        root.chmod(0o555)


def notify_webui(changed_name: str) -> bool:
    port = os.getenv("JM_WEBUI_PORT", "8765")
    base_url = f"http://127.0.0.1:{port}"
    try:
        status_request = urllib.request.Request(f"{base_url}/api/auth/status", headers={"Accept": "application/json"})
        with urllib.request.urlopen(status_request, timeout=2) as response:
            auth = json.load(response)
        csrf = str(auth.get("csrf_token") or "")
        if not auth.get("authenticated") or not csrf:
            raise RuntimeError("WebUI 未提供本机 CSRF 凭证")
    except Exception as error:
        print(f"提示：下载已成功，但 WebUI 刷新失败（无法读取本机凭证：{error}）")
        return False
    payload = json.dumps({"changed_names": [changed_name]}).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/api/scan",
        data=payload,
        headers={"Content-Type": "application/json", "Origin": base_url, "X-CSRF-Token": csrf},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=2):
            pass
        return True
    except Exception as error:
        print(f"提示：下载已成功，但 WebUI 刷新失败（{error}）")
        return False


def parse_album_ids(text: str) -> list[str]:
    """解析空格分隔的本子编号，去重并保留输入顺序。"""
    result: list[str] = []
    seen: set[str] = set()

    for token in text.split():
        normalized = token.strip()
        if normalized[:2].lower() == "jm":
            normalized = normalized[2:]
        if not normalized.isdigit():
            raise ValueError(f"无法识别编号：{token}")
        normalized = str(int(normalized))
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)

    if not result:
        raise ValueError("没有输入任何编号")
    return result


def plan_parallelism(album_count: int) -> int:
    """按待下载本子数量规划并行数，范围固定为 1 到 10。"""
    return max(1, min(10, album_count))


class ProgressPrinter:
    """线程安全的单行动态进度条。"""

    def __init__(self, album_index: int, album_total: int) -> None:
        self.album_total = album_total
        self.album_index = album_index
        self.photo_index = 0
        self.photo_total = 0
        self.done = 0
        self.total = 0
        self.started_at = time.monotonic()
        self.lock = threading.Lock()
        self.interactive = sys.stdout.isatty()

    @staticmethod
    def _clean(text: object, limit: int = 48) -> str:
        value = " ".join(str(text).split())
        return value if len(value) <= limit else value[: limit - 1] + "…"

    def start_album(self, album_id: object, title: object, photo_total: int) -> None:
        with self.lock:
            self.photo_index = 0
            self.photo_total = photo_total
            with PROGRESS_OUTPUT_LOCK:
                print(
                    f"\n[{self.album_index}/{self.album_total}] "
                    f"JM{album_id}  {self._clean(title)}"
                )

    def start_photo(self, photo_id: object, title: object, total: int) -> None:
        with self.lock:
            self.photo_index += 1
            self.done = 0
            self.total = total
            self.started_at = time.monotonic()
            label = f"章节 {self.photo_index}/{self.photo_total} · {self._clean(title, 32)}"
            if not title:
                label = f"章节 {self.photo_index}/{self.photo_total} · {photo_id}"
            self._render(label)

    def advance(self) -> None:
        with self.lock:
            self.done = min(self.done + 1, self.total)
            self._render(f"章节 {self.photo_index}/{self.photo_total}")

    def finish_photo(self) -> None:
        with self.lock:
            if self.total:
                self.done = self.total
            self._render(f"章节 {self.photo_index}/{self.photo_total}")
            with PROGRESS_OUTPUT_LOCK:
                print()

    def finish_album(self) -> None:
        with PROGRESS_OUTPUT_LOCK:
            print(f"✓ JM 本子完成（批次 {self.album_index}/{self.album_total}）")

    def fail_album(self, album_id: str, error: BaseException) -> None:
        with self.lock:
            with PROGRESS_OUTPUT_LOCK:
                if self.interactive:
                    sys.stdout.write("\r\033[2K")
                print(f"✗ JM{album_id} 下载失败：{self._clean(error, 120)}")

    def _render(self, label: str) -> None:
        ratio = self.done / self.total if self.total else 0.0
        terminal_width = shutil.get_terminal_size((100, 20)).columns
        bar_width = max(12, min(32, terminal_width - 62))
        filled = int(bar_width * ratio)
        bar = "█" * filled + "░" * (bar_width - filled)
        elapsed = max(time.monotonic() - self.started_at, 0.001)
        speed = self.done / elapsed
        line = (
            f"{label}  |{bar}| "
            f"{self.done:>{len(str(max(self.total, 1)))}}/{self.total} "
            f"{ratio:>6.1%}  {speed:4.1f} 张/秒"
        )
        with PROGRESS_OUTPUT_LOCK:
            sys.stdout.write("\r\033[2K" + line)
            sys.stdout.flush()


def run(album_ids: list[str]) -> int:
    os.environ["JM_DOWNLOAD_DIR"] = str(DOWNLOAD_DIR)
    os.environ["JM_OPTION_PATH"] = str(OPTION_FILE)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    try:
        import jmcomic
        from jmcomic import DirRule
    except ImportError:
        print("找不到 JM 下载器环境，请重新部署。", file=sys.stderr)
        return 2

    jmcomic.JmModuleConfig.disable_jm_log()
    pending_ids: list[str] = []
    cancel_event = threading.Event()
    for album_id in album_ids:
        final_existing = existing_final_dir(album_id)
        if final_existing:
            print(f"跳过 JM{album_id}：正式书库已存在 {final_existing.name}")
            continue
        pending_ids.append(album_id)

    if not pending_ids:
        print("\n批量任务结束：成功 0，失败 0。")
        print(f"下载目录：{DOWNLOAD_DIR}")
        return 0

    def download_one(album_id: str, album_index: int) -> tuple[str, int, Path]:
        with album_lock(DOWNLOAD_DIR, album_id):
            return download_one_unlocked(album_id, album_index)

    def download_one_unlocked(album_id: str, album_index: int) -> tuple[str, int, Path]:
        if cancel_event.is_set():
            raise KeyboardInterrupt
        if existing_final_dir(album_id):
            raise RuntimeError(f"正式书库已存在 JM{album_id}，已跳过本次下载")

        incoming_dir = DOWNLOAD_DIR / ".incoming"
        incoming_dir.mkdir(parents=True, exist_ok=True)
        part_dir = incoming_dir / f"{album_id} JM{album_id}.part"
        option = jmcomic.create_option_by_file(str(OPTION_FILE))
        # 每次只显示一个章节的进度；章节里的图片仍按 option.yml 并发下载。
        option.download.threading.photo = 1
        option.dir_rule = DirRule("Bd / (P{Pindex})-{Ptitle}", base_dir=str(part_dir))
        progress = ProgressPrinter(album_index, len(pending_ids))
        album_title = f"JM{album_id}"

        class ProgressDownloader(jmcomic.JmDownloader):
            def before_album(self, album):
                nonlocal album_title
                super().before_album(album)
                album_title = str(getattr(album, "name", "") or f"JM{album.id}")
                progress.start_album(album.id, album.name, len(album))

            def before_photo(self, photo):
                super().before_photo(photo)
                progress.start_photo(photo.id, photo.name, len(photo))

            def before_image(self, image, img_save_path):
                if cancel_event.is_set():
                    raise KeyboardInterrupt
                super().before_image(image, img_save_path)
                if image.exists and image.cache:
                    progress.advance()

            def after_image(self, image, img_save_path):
                super().after_image(image, img_save_path)
                progress.advance()

            def after_photo(self, photo):
                super().after_photo(photo)
                progress.finish_photo()

            def after_album(self, album):
                super().after_album(album)
                progress.finish_album()

        jmcomic.download_album(
            album_id,
            option=option,
            downloader=ProgressDownloader,
            check_exception=True,
        )
        if cancel_event.is_set():
            raise KeyboardInterrupt
        images = validate_images(part_dir)
        candidate_title = safe_folder_text(album_title, f"JM{album_id}")
        final_dir = DOWNLOAD_DIR / f"{album_id} {candidate_title}"
        if final_dir.exists() or existing_final_dir(album_id):
            raise RuntimeError(f"正式书库已存在 JM{album_id}，临时目录保留待人工处理：{part_dir.name}")
        # Move first, then lock: .incoming carries com.apple.macl on this machine,
        # which refuses to rename a read-only (0555) entry out of it (EACCES).
        os.replace(part_dir, final_dir)
        set_read_only(final_dir)
        notify_webui(final_dir.name)
        return album_id, len(images), final_dir

    album_index = {album_id: index for index, album_id in enumerate(pending_ids, start=1)}

    def download_batch(batch_ids: list[str], attempt_label: str) -> tuple[int, dict[str, BaseException]]:
        parallelism = plan_parallelism(len(batch_ids))
        print(f"{attempt_label}自动规划并行数：{parallelism}（待下载 {len(batch_ids)} 个）")
        succeeded = 0
        failures: dict[str, BaseException] = {}
        future_to_album = {}
        executor = ThreadPoolExecutor(max_workers=parallelism, thread_name_prefix="jm-download")
        try:
            for album_id in batch_ids:
                future_to_album[executor.submit(download_one, album_id, album_index[album_id])] = album_id

            for future in as_completed(future_to_album):
                album_id = future_to_album[future]
                try:
                    _, image_count, final_dir = future.result()
                    with PROGRESS_OUTPUT_LOCK:
                        print(f"已验证 {image_count} 张图片并原子入库：{final_dir.name}")
                    succeeded += 1
                except Exception as error:
                    failures[album_id] = error
                    # Each worker has its own progress printer; keep failure output
                    # in the main thread so the batch summary remains deterministic.
                    with PROGRESS_OUTPUT_LOCK:
                        print(f"✗ JM{album_id} 下载失败：{ProgressPrinter._clean(error, 120)}")
        except KeyboardInterrupt:
            cancel_event.set()
            for future in future_to_album:
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)
        return succeeded, failures

    retry_delays = (1, 2, 30)
    succeeded = 0
    current_ids = pending_ids
    failures: dict[str, BaseException] = {}
    try:
        for attempt in range(len(retry_delays) + 1):
            if attempt:
                delay = retry_delays[attempt - 1]
                print(f"\n发现 {len(current_ids)} 个失败任务，第 {attempt} 次重试将在 {delay} 秒后开始。")
                if cancel_event.wait(delay):
                    raise KeyboardInterrupt
                print(f"开始第 {attempt} 次重试：" + " ".join(current_ids))

            round_succeeded, failures = download_batch(
                current_ids,
                "" if attempt == 0 else f"第 {attempt} 次重试，",
            )
            succeeded += round_succeeded
            if not failures:
                break
            current_ids = [album_id for album_id in current_ids if album_id in failures]
    except KeyboardInterrupt:
        cancel_event.set()
        print("\n已取消。")
        return 130

    failed = [album_id for album_id in pending_ids if album_id in failures]

    print(f"\n批量任务结束：成功 {succeeded}，失败 {len(failed)}。")
    print(f"下载目录：{DOWNLOAD_DIR}")
    if failed:
        print("失败编号：" + " ".join(failed))
        return 1
    return 0


def main() -> int:
    if any(arg in {"-h", "--help"} for arg in sys.argv[1:]):
        print("用法：./批量下载")
        print("启动后输入空格分隔的 JM 编号并回车。")
        return 0

    if len(sys.argv) > 1:
        raw = " ".join(sys.argv[1:])
    else:
        try:
            raw = input("请输入 JM 编号（用空格分隔）：\n> ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return 130

    try:
        album_ids = parse_album_ids(raw)
    except ValueError as error:
        print(f"输入错误：{error}", file=sys.stderr)
        return 2

    print(f"已识别 {len(album_ids)} 个编号：" + " ".join(album_ids))
    return run(album_ids)


if __name__ == "__main__":
    raise SystemExit(main())
