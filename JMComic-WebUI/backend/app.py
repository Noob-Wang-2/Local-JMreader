from __future__ import annotations

import hashlib
import ipaddress
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.cookies import SimpleCookie
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from backend.config import ALLOWED_NETWORKS, AUTH_DIR, BACKUP_DIR, CRAWLER_PYTHON, DATA_DIR, DISCOVER_COVER_DIR, DOWNLOADS_DIR, EXPORTS_DIR, HOST, LOG_DIR, OPTION_FILE, PORT, THUMBNAIL_DIR, WEBUI_DIR, ensure_directories
from backend.database import Database
from backend.platform_support import reveal_command
from backend.services.auth import AuthService, COOKIE_NAME, DeviceCapacityError
from backend.services.downloader import DownloaderService, DownloadCancelled
from backend.services.instance_lock import DataDirectoryLock, InstanceAlreadyRunning
from backend.services.discover import OnlineDiscoverService
from backend.services.exporter import ExportError, export_7z, find_7z
from backend.services.scanner import ScanCancelled, Scanner, parse_root_name, utc_now
from backend.services.thumbnails import ThumbnailService
from backend.services.titles_xlsx import (
    MAX_DISPLAY_TITLE_LENGTH,
    MAX_IMPORT_BYTES,
    build_titles_workbook,
    read_titles_workbook,
)


FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
LIBRARY_PAGE_SIZE = 36
TITLE_IMPORT_TTL_SECONDS = 30 * 60
TITLE_IMPORT_CACHE_LIMIT = 20
BACKUP_TABLES = ("library_items", "pages", "reading_progress", "tags", "item_tags", "aliases", "tasks", "recommendations", "actions", "title_import_logs", "meta")
BACKUP_REQUIRED_TABLES = frozenset(BACKUP_TABLES) - {"reading_progress"}
BACKUP_DELETE_ORDER = ("item_tags", "reading_progress", "pages", "library_items", "tags", "aliases", "tasks", "recommendations", "actions", "title_import_logs", "meta")
LAN_RESTART_SCRIPT = WEBUI_DIR / "scripts" / "restart-as-lan.sh"
LOCAL_RESTART_SCRIPT = WEBUI_DIR / "scripts" / "restart-as-local.sh"
LOGGER = logging.getLogger("jm-webui")


class LanAddressError(RuntimeError):
    """No safe RFC1918 address is available for LAN startup."""


class LanRestartConflict(RuntimeError):
    """The current process cannot safely restart as a LAN service."""


def private_ipv4(value: str) -> str | None:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    private_ranges = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
    )
    return str(address) if isinstance(address, ipaddress.IPv4Address) and any(address in network for network in private_ranges) else None


def command_output(arguments: list[str]) -> str:
    try:
        result = subprocess.run(arguments, check=False, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def discover_lan_ipv4() -> tuple[str, str]:
    explicit = os.getenv("JM_WEBUI_LAN_IP", "").strip()
    if explicit:
        address = private_ipv4(explicit)
        if not address:
            raise LanAddressError("JM_WEBUI_LAN_IP 必须是 RFC1918 私有 IPv4 地址")
        return address, "environment"

    route = command_output(["/sbin/route", "-n", "get", "default"])
    match = re.search(r"^\s*interface:\s*(\S+)", route, re.MULTILINE)
    default_interface = match.group(1) if match else ""
    candidates = ([default_interface] if default_interface else []) + [f"en{index}" for index in range(10)]
    seen: set[str] = set()
    for interface in candidates:
        if not interface or interface in seen or interface.startswith("utun"):
            continue
        seen.add(interface)
        address = private_ipv4(command_output(["/usr/sbin/ipconfig", "getifaddr", interface]))
        if address:
            return address, interface
    raise LanAddressError("没有找到可用的私有局域网 IPv4，请连接家庭 Wi-Fi 后重试")


def json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"not JSON serializable: {type(value)!r}")


def as_dict(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


class App:
    def __init__(self) -> None:
        ensure_directories()
        self.db = Database(DATA_DIR / "library.db")
        self.auth = AuthService(self.db, AUTH_DIR)
        try:
            self.allowed_networks = tuple(ipaddress.ip_network(value.strip(), strict=False) for value in ALLOWED_NETWORKS.split(",") if value.strip())
        except ValueError as error:
            raise RuntimeError(f"JM_WEBUI_ALLOWED_NETWORKS 配置无效：{error}") from error
        if not self.allowed_networks:
            raise RuntimeError("JM_WEBUI_ALLOWED_NETWORKS 不能为空")
        self.thumbnail_service = ThumbnailService(THUMBNAIL_DIR)
        self.scanner = Scanner(self.db, DOWNLOADS_DIR, self.thumbnail_service)
        self.tasks = ThreadPoolExecutor(max_workers=4, thread_name_prefix="jm-webui")
        self.scan_tasks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jm-scan")
        self.export_tasks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jm-export")
        self.download_tasks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jm-download")
        self.task_events: dict[str, threading.Event] = {}
        self.task_lock = threading.Lock()
        self.progress_lock = threading.Lock()
        self.scan_request_lock = threading.Lock()
        self.scan_task_id: str | None = None
        self.scan_request: dict[str, Any] | None = None
        self.maintenance_mode = False
        self.lan_restart_lock = threading.Lock()
        self.lan_restart_pending = False
        self.maintenance_lock = threading.RLock()
        self.title_imports: dict[str, dict[str, Any]] = {}
        self.title_import_lock = threading.Lock()
        self.seed_recommendations()
        self.downloader = DownloaderService(self.db, self.incremental_scan)
        self.discover_service = OnlineDiscoverService(self.db)
        self.recover_interrupted_tasks()
        self.start_scan()

    def seed_recommendations(self) -> None:
        source = WEBUI_DIR / "data" / "recommendations.json"
        if not source.is_file():
            return
        try:
            entries = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict) or not str(entry.get("external_id", "")).isdigit():
                continue
            self.db.execute(
                "INSERT OR IGNORE INTO recommendations(external_id, title, tags_json, cover_url) VALUES (?, ?, ?, ?)",
                (str(entry["external_id"]), str(entry.get("title", f"JM{entry['external_id']}")), self.db.json(entry.get("tags", [])), str(entry.get("cover_url", ""))),
            )
        self.db.commit()

    def start_scan(self, changed_names: set[str] | None = None, force: bool = False) -> str:
        with self.scan_request_lock:
            if self.scan_task_id:
                request = self.scan_request or {"changed_names": None, "force": False}
                if request["changed_names"] is None or changed_names is None:
                    request["changed_names"] = None
                else:
                    request["changed_names"] = set(request["changed_names"]) | set(changed_names)
                request["force"] = bool(request["force"] or force)
                self.scan_request = request
                self.db.execute("UPDATE tasks SET params_json=?, updated_at=? WHERE id=?", (self.db.json({"changed_names": sorted(request["changed_names"]) if request["changed_names"] is not None else None, "force": request["force"]}), utc_now(), self.scan_task_id))
                self.db.commit()
                return self.scan_task_id
            task_id = self.create_task("scan", {"changed_names": sorted(changed_names) if changed_names else None, "force": force})
            self.scan_task_id = task_id
            self.scan_request = {"changed_names": set(changed_names) if changed_names else None, "force": force}
        self.scan_tasks.submit(self._run_scan, task_id)
        return task_id

    def incremental_scan(self, changed_names: set[str]) -> None:
        self.start_scan(changed_names)

    def create_task(self, kind: str, params: dict[str, Any]) -> str:
        if getattr(self, "maintenance_mode", False):
            raise RuntimeError("服务正在切换模式，请稍后重试")
        task_id = uuid.uuid4().hex
        now = utc_now()
        with self.maintenance_lock:
            self.db.execute(
                "INSERT INTO tasks(id, kind, status, params_json, created_at, updated_at) VALUES (?, ?, 'waiting', ?, ?, ?)",
                (task_id, kind, self.db.json(params), now, now),
            )
            self.db.commit()
        with self.task_lock:
            self.task_events[task_id] = threading.Event()
        return task_id

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utc_now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with getattr(self, "progress_lock", threading.Lock()):
            self.db.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", tuple(fields.values()) + (task_id,))
            self.db.commit()

    def mark_running(self, task_id: str) -> bool:
        cursor = self.db.execute(
            "UPDATE tasks SET status='running', updated_at=? WHERE id=? AND status='waiting' AND cancel_requested=0",
            (utc_now(), task_id),
        )
        self.db.commit()
        return cursor.rowcount == 1

    def task_event(self, task_id: str) -> threading.Event:
        with self.task_lock:
            return self.task_events.setdefault(task_id, threading.Event())

    def finish_task(self, task_id: str) -> None:
        with self.task_lock:
            self.task_events.pop(task_id, None)
        try:
            row = self.db.execute("SELECT kind FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row and row["kind"] == "scan":
                self.db.execute(
                    "DELETE FROM tasks WHERE kind='scan' AND status IN ('completed', 'cancelled') AND id NOT IN (SELECT id FROM tasks WHERE kind='scan' ORDER BY created_at DESC LIMIT 20)"
                )
                self.db.commit()
        except Exception:
            LOGGER.exception("清理扫描任务历史失败 task=%s", task_id)

    def recover_interrupted_tasks(self) -> int:
        cursor = self.db.execute(
            "UPDATE tasks SET status='failed', error='服务已重启，任务未完成，请重试', finished_at=?, updated_at=? "
            "WHERE status IN ('waiting', 'running')",
            (utc_now(), utc_now()),
        )
        self.db.commit()
        return cursor.rowcount

    def _run_scan(self, task_id: str, initial_changed_names: set[str] | None = None, initial_force: bool = False) -> None:
        try:
            if not self.mark_running(task_id):
                return
            event = self.task_event(task_id)
            while True:
                scan_lock = getattr(self, "scan_request_lock", None)
                if scan_lock:
                    with scan_lock:
                        request = self.scan_request or {"changed_names": initial_changed_names, "force": initial_force}
                        self.scan_request = None
                else:
                    request = {"changed_names": initial_changed_names, "force": initial_force}
                    initial_changed_names = None
                    initial_force = False
                changed_names = request["changed_names"]
                force = bool(request["force"])
                result = self.scanner.scan(changed_names, force=force, is_cancelled=event.is_set)
                if scan_lock:
                    with scan_lock:
                        pending = self.scan_request
                else:
                    pending = None
                if pending:
                    self.update_task(task_id, current_file="合并后续扫描请求…", progress=0)
                    continue
                self.update_task(task_id, status="completed", progress=1, current_file=f"新增 {result['added']} · 更新 {result['changed']} · 问题 {result['issues']}", finished_at=utc_now())
                break
        except ScanCancelled as error:
            self.update_task(task_id, status="cancelled", error=str(error), finished_at=utc_now())
        except Exception as error:
            self.update_task(task_id, status="failed", error=str(error), finished_at=utc_now())
        finally:
            scan_lock = getattr(self, "scan_request_lock", None)
            if scan_lock:
                with scan_lock:
                    self.scan_task_id = None
                    self.scan_request = None
            self.finish_task(task_id)
            self.db.close()

    def start_export(self, item_ids: list[str]) -> str:
        task_id = self.create_task("export", {"item_ids": item_ids})
        self.export_tasks.submit(self._run_export, task_id, item_ids)
        return task_id

    def _run_export(self, task_id: str, item_ids: list[str]) -> None:
        try:
            if not self.mark_running(task_id):
                return
            rows = []
            for item_id in item_ids:
                row = self.db.execute("SELECT id, root_relpath, title FROM library_items WHERE id = ?", (item_id,)).fetchone()
                if not row:
                    continue
                root = (DOWNLOADS_DIR / row["root_relpath"]).resolve()
                if not self.is_allowed_library_path(root) or not root.is_dir():
                    raise ExportError(f"无法访问书库目录：{row['title']}")
                rows.append((row["root_relpath"], root))
            if not rows:
                raise ExportError("没有找到可导出的漫画")
            destination = EXPORTS_DIR / f"JM-library-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{uuid.uuid4().hex[:8]}.7z"
            event = self.task_event(task_id)
            export_7z(rows, destination, event.is_set, lambda progress, current: self.update_task(task_id, progress=progress, current_file=current))
            self.update_task(task_id, status="completed", progress=1, artifact_path=str(destination), finished_at=utc_now())
        except ExportError as error:
            status = "cancelled" if "取消" in str(error) else "failed"
            self.update_task(task_id, status=status, error=str(error), finished_at=utc_now())
        except Exception as error:
            self.update_task(task_id, status="failed", error=str(error), finished_at=utc_now())
        finally:
            self.finish_task(task_id)
            self.db.close()

    def start_download(self, external_id: str, title: str = "") -> str:
        task_id = self.create_task("download", {"external_id": external_id, "title": title})
        self.download_tasks.submit(self._run_download, task_id, external_id, title)
        return task_id

    def _run_download(self, task_id: str, external_id: str, title: str) -> None:
        try:
            if not self.mark_running(task_id):
                return
            event = self.task_event(task_id)
            if not title:
                try:
                    title = self.fetch_album_title(external_id)
                except Exception:
                    title = ""
                title = title or f"JM{external_id}"
                self.update_task(task_id, params_json=self.db.json({"external_id": external_id, "title": title}), current_file=f"准备下载：{title}")
            if event.is_set():
                raise DownloadCancelled("任务已取消，尚未开始下载")

            def update(progress: float, current: str, processed: int, total: int) -> None:
                row = self.db.execute("SELECT processed, total FROM tasks WHERE id = ?", (task_id,)).fetchone()
                old_processed = int(row["processed"]) if row else 0
                old_total = int(row["total"]) if row else 0
                next_processed = old_processed + processed
                next_total = max(old_total, total)
                computed_progress = progress if progress else (next_processed / next_total if next_total else 0)
                computed_progress = max(0.0, min(1.0, float(computed_progress)))
                if next_total:
                    next_processed = min(next_processed, next_total)
                self.update_task(task_id, progress=computed_progress, current_file=current, processed=next_processed, total=next_total)

            final_dir = self.downloader.download(external_id, title, task_id, event.is_set, update)
            self.update_task(task_id, status="completed", progress=1, current_file=f"已进入书库：{final_dir.name}", finished_at=utc_now())
        except DownloadCancelled as error:
            self.update_task(task_id, status="cancelled", error=str(error), finished_at=utc_now())
        except Exception as error:
            self.update_task(task_id, status="failed", error=str(error), finished_at=utc_now())
        finally:
            self.finish_task(task_id)
            self.db.close()

    def cancel_task(self, task_id: str) -> bool:
        with self.task_lock:
            event = self.task_events.get(task_id)
        row = self.db.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return False
        if event:
            event.set()
        self.update_task(task_id, cancel_requested=1)
        if row["status"] == "waiting":
            self.update_task(task_id, status="cancelled", error="任务已取消", finished_at=utc_now())
        return True

    def queue_download_batch(self, raw_ids: list[Any]) -> dict[str, Any]:
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError("ids 必须是非空数组")
        if len(raw_ids) > 100:
            raise ValueError("一次最多 100 个编号")
        items: list[dict[str, Any]] = []
        task_ids: list[str] = []
        seen: set[str] = set()
        for raw in raw_ids:
            external_id = self.normalize_jm_id(raw)
            if external_id is None:
                items.append({"id": str(raw).strip(), "status": "invalid", "message": "编号必须是 1-8 位数字"})
                continue
            if external_id in seen:
                continue
            seen.add(external_id)
            if not hasattr(self, "db"):
                task_id = self.start_download(external_id, "")
                task_ids.append(task_id)
                items.append({"id": external_id, "status": "queued", "task_id": task_id, "title": f"JM{external_id}"})
                continue
            with self.maintenance_lock:
                existing = self.find_album_dir(external_id)
                if existing:
                    items.append({"id": external_id, "status": "already_in_library", "message": "书库中已存在", "title": existing.name})
                    continue
                active_task_id = None
                for row in self.db.execute("SELECT id, params_json FROM tasks WHERE kind='download' AND status IN ('waiting', 'running')").fetchall():
                    try:
                        params = json.loads(row["params_json"])
                    except (TypeError, ValueError):
                        continue
                    if str(params.get("external_id", "")) == external_id:
                        active_task_id = row["id"]
                        break
                if active_task_id:
                    task_ids.append(active_task_id)
                    items.append({"id": external_id, "status": "already_queued", "task_id": active_task_id, "title": f"JM{external_id}"})
                    continue
                task_id = self.start_download(external_id, "")
            task_ids.append(task_id)
            items.append({"id": external_id, "status": "queued", "task_id": task_id, "title": f"JM{external_id}"})
        return {"items": items, "task_ids": task_ids}

    def retry_task(self, task_id: str) -> str | None:
        row = self.db.execute("SELECT kind, params_json, status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row or row["status"] not in {"failed", "cancelled"}:
            return None
        params = json.loads(row["params_json"])
        if row["kind"] == "export":
            return self.start_export(params.get("item_ids", []))
        if row["kind"] == "download":
            return self.start_download(str(params.get("external_id", "")), str(params.get("title", "")))
        return self.start_scan()

    def cleanup_tasks(self, kind: str | None = None) -> int:
        if kind and kind not in {"scan", "download", "export"}:
            raise ValueError("任务类型无效")
        if kind:
            cursor = self.db.execute("DELETE FROM tasks WHERE kind = ? AND status IN ('completed', 'cancelled')", (kind,))
        else:
            cursor = self.db.execute("DELETE FROM tasks WHERE status IN ('completed', 'cancelled')")
        self.db.commit()
        return cursor.rowcount

    def is_allowed_library_path(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(DOWNLOADS_DIR.resolve())
            return True
        except ValueError:
            return False

    def normalize_jm_id(self, raw: Any) -> str | None:
        """Accept 1-8 digit JM ids with optional JM prefix; return normalized id or None."""
        value = str(raw).strip().lower()
        if value.startswith("jm"):
            value = value[2:].strip()
        return value if re.fullmatch(r"\d{1,8}", value) else None

    def service_status(self, server: ThreadingHTTPServer) -> dict[str, Any]:
        listening_host = str(server.server_address[0])
        port = int(server.server_address[1])
        mode = "lan" if listening_host in {"0.0.0.0", "::"} else "local"
        try:
            lan_ip, _interface = discover_lan_ipv4()
        except LanAddressError:
            lan_ip = None
        return {
            "mode": mode,
            "listening_host": listening_host,
            "port": port,
            "lan_ip": lan_ip,
            "lan_url": f"http://{lan_ip}:{port}" if lan_ip else None,
            "allowed_networks": [str(network) for network in self.allowed_networks],
            "platform": sys.platform,
            "lan_restart_supported": sys.platform == "darwin" and LAN_RESTART_SCRIPT.is_file(),
        }

    def active_download_count(self) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) AS count FROM tasks WHERE kind='download' AND status IN ('waiting', 'running')"
        ).fetchone()
        return int(row["count"] if row else 0)

    def active_task_count(self) -> int:
        row = self.db.execute("SELECT COUNT(*) AS count FROM tasks WHERE status IN ('waiting', 'running')").fetchone()
        return int(row["count"] if row else 0)

    def _request_service_restart(self, server: ThreadingHTTPServer, script: Path, target_mode: str) -> tuple[int, dict[str, Any]]:
        status = self.service_status(server)
        if (target_mode == "lan" and status["mode"] == "lan") or (target_mode == "local" and status["mode"] == "local"):
            return 200, {"ok": True, "restarting": False, "message": "目标连接模式已经在运行", "service": status}
        with self.lan_restart_lock:
            if self.lan_restart_pending:
                raise LanRestartConflict("局域网切换已在进行，请稍候")
            active = self.active_task_count()
            if active:
                raise LanRestartConflict(f"仍有 {active} 个后台任务正在运行或等待，请先等待完成或取消")
            if not script.is_file():
                raise RuntimeError("缺少服务切换辅助脚本")
            self.maintenance_mode = True
            environment = os.environ.copy()
            try:
                if target_mode == "lan":
                    lan_ip, _interface = discover_lan_ipv4()
                else:
                    lan_ip = None
            except Exception:
                self.maintenance_mode = False
                raise
            if target_mode == "lan":
                environment["JM_WEBUI_LAN_IP"] = lan_ip
                environment["JM_WEBUI_PORT"] = str(server.server_address[1])
                target_url = f"http://{lan_ip}:{server.server_address[1]}"
            else:
                environment.pop("JM_WEBUI_HOST", None)
                environment.pop("JM_WEBUI_ALLOWED_NETWORKS", None)
                environment["JM_WEBUI_PORT"] = str(server.server_address[1])
                target_url = f"http://127.0.0.1:{server.server_address[1]}"
            log_path = LOG_DIR / "service-switch.log"
            try:
                with log_path.open("ab") as log_handle:
                    subprocess.Popen(
                        [str(script), str(os.getpid())],
                        cwd=str(WEBUI_DIR),
                        env=environment,
                        stdin=subprocess.DEVNULL,
                        stdout=log_handle,
                        stderr=log_handle,
                        start_new_session=True,
                        close_fds=True,
                    )
            except OSError as error:
                self.maintenance_mode = False
                raise RuntimeError(f"无法启动服务切换辅助脚本：{error}") from error
            self.lan_restart_pending = True
        threading.Thread(target=self._shutdown_after_response, args=(server,), daemon=True, name="jm-service-restart").start()
        return 202, {
            "ok": True,
            "restarting": True,
            "message": "正在切换连接模式",
            "service_url": target_url,
            "lan_url": target_url if target_mode == "lan" else None,
        }

    def request_lan_restart(self, server: ThreadingHTTPServer) -> tuple[int, dict[str, Any]]:
        return self._request_service_restart(server, LAN_RESTART_SCRIPT, "lan")

    def request_local_restart(self, server: ThreadingHTTPServer) -> tuple[int, dict[str, Any]]:
        return self._request_service_restart(server, LOCAL_RESTART_SCRIPT, "local")

    @staticmethod
    def _shutdown_after_response(server: ThreadingHTTPServer) -> None:
        time.sleep(0.35)
        server.shutdown()

    def find_album_dir(self, external_id: str) -> Path | None:
        """Return only a formal-library directory for this id."""
        if DOWNLOADS_DIR.is_dir():
            for path in DOWNLOADS_DIR.iterdir():
                if path.is_dir() and not path.name.startswith(".") and parse_root_name(path.name)[0] == external_id:
                    return path
        return None

    def list_incoming(self) -> list[dict[str, Any]]:
        incoming = DOWNLOADS_DIR / ".incoming"
        if not incoming.is_dir():
            return []
        result: list[dict[str, Any]] = []
        for path in sorted(incoming.iterdir(), key=lambda item: item.stat().st_mtime_ns if item.exists() else 0, reverse=True):
            if not path.is_dir() or not path.name.endswith(".part") or path.name.startswith("."):
                continue
            match = re.match(r"^(\d+)\s", path.name)
            size = sum(child.stat().st_size for child in path.rglob("*") if child.is_file())
            modified = max((child.stat().st_mtime for child in path.rglob("*")), default=path.stat().st_mtime)
            if size < 1024 * 1024:
                size_label = f"{max(1, round(size / 1024))} KB"
            elif size < 1024 * 1024 * 1024:
                size_label = f"{size / 1024 / 1024:.1f} MB"
            else:
                size_label = f"{size / 1024 / 1024 / 1024:.2f} GB"
            result.append({"external_id": match.group(1) if match else "", "name": path.name, "size": size, "size_label": size_label, "modified_at": datetime.fromtimestamp(modified).strftime("%Y-%m-%d %H:%M:%S"), "retryable": True})
        return result

    def fetch_album_title(self, external_id: str) -> str:
        """Best-effort online title lookup (short timeout); empty string on failure."""
        import sys
        crawler_src = str(CRAWLER_PYTHON.parent.parent / "src")
        if crawler_src not in sys.path:
            sys.path.insert(0, crawler_src)
        import jmcomic

        jmcomic.JmModuleConfig.disable_jm_log()
        os.environ["JM_DOWNLOAD_DIR"] = str(DOWNLOADS_DIR)
        option = jmcomic.create_option_by_file(str(OPTION_FILE))
        option.client.retry_times = 1
        option.client.postman.meta_data.timeout = 6
        album = option.new_jm_client().get_album_detail(external_id)
        return str(getattr(album, "name", "") or "").strip()

    def item_tags(self, item_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT t.id, t.name, t.canonical_name, t.kind, t.source, t.status, it.source AS item_source, it.locked, it.confidence FROM tags t JOIN item_tags it ON it.tag_id = t.id WHERE it.item_id = ? ORDER BY t.kind, t.canonical_name",
            (item_id,),
        ).fetchall()
        return [as_dict(row) for row in rows]

    def rebuild_fts(self, item_id: str) -> None:
        row = self.db.execute("SELECT title, source_title, display_title, root_relpath, external_id, note, author_text FROM library_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return
        tags = self.item_tags(item_id)
        content = " ".join([item_id, row["title"], row["source_title"] or "", row["display_title"] or "", row["root_relpath"], row["external_id"] or "", row["note"], row["author_text"]] + [f"{tag['name']} {tag['canonical_name']}" for tag in tags])
        self.db.execute("DELETE FROM library_fts WHERE item_id = ?", (item_id,))
        self.db.execute("INSERT INTO library_fts(item_id, content) VALUES (?, ?)", (item_id, content))

    def update_cover(self, item_id: str, page_number: Any) -> dict[str, Any]:
        """Change the WebUI cover page without touching the read-only library."""
        item = self.db.execute("SELECT * FROM library_items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            raise ValueError("找不到漫画")

        if page_number in (None, ""):
            page_index = 0
            cover_source = "auto"
        else:
            if isinstance(page_number, bool):
                raise ValueError("封面页码必须是正整数")
            try:
                page_number = int(str(page_number).strip())
            except (TypeError, ValueError) as error:
                raise ValueError("封面页码必须是正整数") from error
            if page_number < 1:
                raise ValueError("封面页码必须是正整数")
            page_index = page_number - 1
            cover_source = "manual"

        page = self.db.execute(
            "SELECT page_index, relpath FROM pages WHERE item_id = ? AND page_index = ?",
            (item_id, page_index),
        ).fetchone()
        if not page:
            raise ValueError(f"封面页码必须在 1–{item['page_count']} 范围内")
        source = (DOWNLOADS_DIR / page["relpath"]).resolve()
        if not self.is_allowed_library_path(source) or not source.is_file():
            raise ValueError("对应页面文件不可用")
        try:
            cover_fingerprint = self.thumbnail_service.source_version(source)
            self.thumbnail_service.ensure_thumbnail(item_id, source, cover_fingerprint)
        except (OSError, RuntimeError, ValueError) as error:
            raise ValueError(f"无法生成封面缩略图：{error}") from error

        now = utc_now()
        self.db.execute(
            "UPDATE library_items SET cover_relpath=?, cover_page_index=?, cover_source=?, cover_fingerprint=?, cover_updated_at=?, updated_at=? WHERE id=?",
            (page["relpath"], None if cover_source == "auto" else page_index, cover_source, cover_fingerprint, now, now, item_id),
        )
        self.db.commit()
        saved = self.db.execute("SELECT * FROM library_items WHERE id = ?", (item_id,)).fetchone()
        return self.item_json(saved)

    def default_reading_direction(self) -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key = 'default_reading_direction'").fetchone()
        direction = row["value"] if row else "ltr"
        return direction if direction in {"ltr", "rtl"} else "ltr"

    def title_export(self) -> tuple[bytes, str]:
        rows = self.db.execute(
            "SELECT id, external_id, root_relpath, source_title, title, display_title FROM library_items ORDER BY CAST(COALESCE(external_id, '0') AS INTEGER), root_relpath COLLATE NOCASE"
        ).fetchall()
        items = [as_dict(row) for row in rows]
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return build_titles_workbook(items), f"JM-titles-{timestamp}.xlsx"

    def preview_title_import(self, filename: str, raw: bytes) -> dict[str, Any]:
        records = read_titles_workbook(raw)
        items = {
            row["id"]: as_dict(row)
            for row in self.db.execute("SELECT id, source_title, title, display_title FROM library_items").fetchall()
        }
        summary = {"updated": 0, "unchanged": 0, "blank": 0, "unmatched": 0, "duplicate": 0, "format_errors": 0, "warnings": 0}
        changes: list[dict[str, Any]] = []
        updates: dict[str, str] = {}
        seen: set[str] = set()
        duplicate_ids: set[str] = set()

        for record in records:
            item_id = str(record.get("item_id", "")).strip()
            row_number = record["row_number"]
            if record.get("formula_columns"):
                summary["format_errors"] += 1
                changes.append({"row_number": row_number, "item_id": item_id, "status": "格式错误", "message": f"包含公式列：{'、'.join(record['formula_columns'])}"})
                continue
            if not item_id:
                summary["format_errors"] += 1
                changes.append({"row_number": row_number, "item_id": "", "status": "格式错误", "message": "item_id 不能为空"})
                continue
            if item_id in seen:
                duplicate_ids.add(item_id)
                changes.append({"row_number": row_number, "item_id": item_id, "status": "重复冲突", "message": "同一个 item_id 出现多次，本项目不会导入"})
                continue
            seen.add(item_id)
            if item_id not in items:
                summary["unmatched"] += 1
                changes.append({"row_number": row_number, "item_id": item_id, "status": "无法匹配", "message": "书库中不存在该 item_id"})
                continue
            new_title = str(record.get("新显示名", "")).strip()
            if not new_title:
                summary["blank"] += 1
                changes.append({"row_number": row_number, "item_id": item_id, "status": "留空跳过", "before": items[item_id].get("display_title") or items[item_id].get("source_title") or items[item_id].get("title") or "", "after": ""})
                continue
            warning = ""
            if len(new_title) > MAX_DISPLAY_TITLE_LENGTH:
                new_title = new_title[:MAX_DISPLAY_TITLE_LENGTH]
                summary["warnings"] += 1
                warning = f"标题超过 {MAX_DISPLAY_TITLE_LENGTH} 字，已截断"
            before = items[item_id].get("display_title") or items[item_id].get("source_title") or items[item_id].get("title") or ""
            if new_title == before:
                summary["unchanged"] += 1
                changes.append({"row_number": row_number, "item_id": item_id, "status": "无变化", "before": before, "after": new_title, "message": warning})
                continue
            updates[item_id] = new_title
            summary["updated"] += 1
            changes.append({"row_number": row_number, "item_id": item_id, "status": "将更新", "before": before, "after": new_title, "message": warning})

        if duplicate_ids:
            for item_id in duplicate_ids:
                updates.pop(item_id, None)
                for change in changes:
                    if change.get("item_id") != item_id or change.get("status") == "重复冲突":
                        continue
                    previous_status = change.get("status")
                    summary_key = {"将更新": "updated", "无变化": "unchanged", "留空跳过": "blank", "无法匹配": "unmatched"}.get(previous_status)
                    if summary_key:
                        summary[summary_key] = max(0, summary[summary_key] - 1)
                    change["status"] = "重复冲突"
                    change["message"] = "同一个 item_id 出现多次，本项目不会导入"
        summary["duplicate"] = len(duplicate_ids)
        token = uuid.uuid4().hex
        safe_filename = Path(filename.replace("\\", "/")).name or "titles.xlsx"
        payload = {"token": token, "filename": safe_filename, "updates": updates, "summary": summary, "changes": changes, "created_at": utc_now(), "expires_at": time.monotonic() + TITLE_IMPORT_TTL_SECONDS}
        self.prune_title_imports()
        with self.title_import_lock:
            self.title_imports[token] = payload
            while len(self.title_imports) > TITLE_IMPORT_CACHE_LIMIT:
                self.title_imports.pop(next(iter(self.title_imports)), None)
        return {"import_token": token, "filename": payload["filename"], "summary": summary, "changes": changes, "can_confirm": summary["format_errors"] == 0}

    def prune_title_imports(self, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        with self.title_import_lock:
            expired = [token for token, payload in self.title_imports.items() if float(payload.get("expires_at", 0)) <= current]
            for token in expired:
                self.title_imports.pop(token, None)

    def confirm_title_import(self, token: str) -> dict[str, Any]:
        self.prune_title_imports()
        with self.title_import_lock:
            payload = self.title_imports.get(token)
        if not payload:
            raise ValueError("导入预览已过期，请重新上传 Excel")
        if payload["summary"]["format_errors"]:
            raise ValueError("导入预览存在格式错误，不能确认")
        backup = self.backup()
        updates = payload["updates"]
        try:
            with self.db.transaction() as connection:
                applied = 0
                for item_id, display_title in updates.items():
                    cursor = connection.execute(
                        "UPDATE library_items SET display_title=?, display_title_source='excel_import', display_title_updated_at=?, updated_at=? WHERE id=?",
                        (display_title, utc_now(), utc_now(), item_id),
                    )
                    if cursor.rowcount:
                        applied += 1
                        self.rebuild_fts(item_id)
                summary = payload["summary"]
                connection.execute(
                    "INSERT INTO title_import_logs(filename, created_at, updated_count, unchanged_count, blank_count, unmatched_count, duplicate_count, format_error_count, backup_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (payload["filename"], utc_now(), applied, summary["unchanged"], summary["blank"], summary["unmatched"], summary["duplicate"], summary["format_errors"], backup["path"]),
                )
        except Exception:
            raise
        with self.title_import_lock:
            self.title_imports.pop(token, None)
        return {"updated": applied, "skipped": summary["unchanged"] + summary["blank"], "unmatched": summary["unmatched"], "duplicate": summary["duplicate"], "backup": backup}

    def item_json(self, row: Any, include_pages: bool = False) -> dict[str, Any]:
        value = as_dict(row)
        value["hidden"] = bool(value.get("hidden"))
        value["issue_ignored"] = bool(value.get("issue_ignored"))
        value["source_title"] = value.get("source_title") or value.get("title") or ""
        value["display_title"] = value.get("display_title") or ""
        value["title"] = value["display_title"] or value["source_title"]
        value["spread_cover_single"] = bool(value.get("spread_cover_single", 1))
        value["reading_layout"] = value.get("reading_layout") if value.get("reading_layout") in {"paged", "vertical"} else "paged"
        value["reading_layout_source"] = value.get("reading_layout_source") if value.get("reading_layout_source") in {"auto", "manual"} else "auto"
        value["reading_layout_locked"] = bool(value.get("reading_layout_locked", 0))
        value["cover_source"] = value.get("cover_source") if value.get("cover_source") in {"auto", "manual"} else "auto"
        cover_index = value.get("cover_page_index")
        try:
            cover_index = int(cover_index) if cover_index is not None else None
        except (TypeError, ValueError):
            cover_index = None
        value["cover_page_index"] = cover_index
        value["cover_page_number"] = cover_index + 1 if cover_index is not None else (1 if int(value.get("page_count") or 0) else None)
        value["missing"] = bool(value.get("missing_count", 0))
        value["default_reading_direction"] = self.default_reading_direction()
        value["effective_reading_direction"] = value.get("reading_direction") if value.get("reading_direction") in {"ltr", "rtl"} else value["default_reading_direction"]
        value["issues"] = json.loads(value.pop("issues_json", "[]"))
        value["metadata"] = json.loads(value.pop("metadata_json", "{}"))
        value["tags"] = self.item_tags(value["id"])
        value["thumbnail_url"] = f"/media/thumb/{quote(value['id'], safe='')}?v={quote(str(value.get('cover_fingerprint') or value.get('modified_ns') or '0'), safe='')}"
        value["rating_label"] = {0: "未评分", 1: "1 星", 2: "2 星", 3: "3 星", 4: "4 星", 5: "5 星", 6: "5 星+"}.get(value.get("rating", 0), "未评分")
        if include_pages:
            page_rows = self.db.execute("SELECT page_index, relpath, file_size FROM pages WHERE item_id = ? ORDER BY page_index", (value["id"],)).fetchall()
            books: dict[str, dict[str, Any]] = {}
            page_values: list[dict[str, Any]] = []
            for page in page_rows:
                relpath = str(page["relpath"])
                root_prefix = f"{value['root_relpath'].rstrip('/')}/"
                inside_path = relpath[len(root_prefix):] if relpath.startswith(root_prefix) else relpath
                book_id = inside_path.split("/", 1)[0] if "/" in inside_path else "__all__"
                if book_id not in books:
                    if book_id == "__all__":
                        book_title = "全部页面"
                    else:
                        book_match = re.match(r"^\((P\d+)\)-(.+)$", book_id)
                        book_title = f"{book_match.group(1)} · {book_match.group(2).strip()}" if book_match else book_id
                    books[book_id] = {"id": book_id, "title": book_title, "page_start": page["page_index"], "page_count": 0}
                books[book_id]["page_count"] += 1
                page_values.append({"page_index": page["page_index"], "file_size": page["file_size"], "book_id": book_id, "url": f"/media/page/{quote(value['id'], safe='')}/{page['page_index']}", "thumbnail_url": f"/media/page-thumb/{quote(value['id'], safe='')}/{page['page_index']}"})
            value["pages"] = page_values
            value["books"] = list(books.values())
        return value

    def list_library(self, query: dict[str, list[str]]) -> dict[str, Any]:
        search = (query.get("search", [""])[0] or "").strip()
        view = query.get("view", ["library"])[0]
        rating = query.get("rating", [""])[0]
        issue = query.get("issue", [""])[0]
        sort = query.get("sort", ["recent"])[0]
        tag_filters = [value.strip() for value in query.get("tag", []) if value.strip()]
        def query_integer(name: str, default: int, minimum: int, maximum: int | None = None) -> int:
            raw = query.get(name, [str(default)])[0]
            try:
                value = int(raw)
            except (TypeError, ValueError) as error:
                raise ValueError(f"{name} 必须是整数") from error
            if value < minimum or (maximum is not None and value > maximum):
                bound = f"{minimum}–{maximum}" if maximum is not None else f"不小于 {minimum}"
                raise ValueError(f"{name} 必须在 {bound} 范围内")
            return value

        if view not in {"library", "hidden"}:
            raise ValueError("view 参数无效")
        page = query_integer("page", 0, 0)
        if view == "library":
            # The library grid chooses a responsive page size. Keep a bounded
            # server-side value so a malformed client cannot request an
            # unbounded page or accidentally revert to the old fixed behavior.
            limit = query_integer("limit", LIBRARY_PAGE_SIZE, 12, 60)
        else:
            limit = query_integer("limit", LIBRARY_PAGE_SIZE, 1, 100)
        if rating and (not rating.isdigit() or int(rating) not in range(0, 7)):
            raise ValueError("rating 必须是 0–6 的整数")
        if issue not in {"", "yes", "ignored"}:
            raise ValueError("issue 参数无效")
        if sort not in {"recent", "name", "id", "rating", "size", "pages"}:
            raise ValueError("sort 参数无效")
        if len(tag_filters) > 20 or any(len(tag) > 120 for tag in tag_filters):
            raise ValueError("tag 筛选条件过多或过长")
        where = ["1=1"]
        params: list[Any] = []
        if view == "library":
            where.append("i.hidden = 0")
        elif view == "hidden":
            where.append("i.hidden = 1")
        if rating.isdigit():
            where.append("i.rating = ?")
            params.append(int(rating))
        if issue == "yes":
            where.append("json_array_length(i.issues_json) > 0 AND i.issue_ignored = 0")
        if issue == "ignored":
            where.append("i.issue_ignored = 1")
        for tag_name in tag_filters:
            where.append("EXISTS (SELECT 1 FROM item_tags it JOIN tags t ON t.id = it.tag_id WHERE it.item_id = i.id AND it.source = 'manual' AND (t.name = ? OR t.canonical_name = ?))")
            params.extend([tag_name, tag_name])
        if search:
            where.append("(i.title LIKE ? OR i.source_title LIKE ? OR i.display_title LIKE ? OR i.root_relpath LIKE ? OR i.external_id LIKE ? OR i.note LIKE ? OR i.author_text LIKE ? OR EXISTS (SELECT 1 FROM item_tags it JOIN tags t ON t.id = it.tag_id WHERE it.item_id = i.id AND (t.name LIKE ? OR t.canonical_name LIKE ?)) OR i.id IN (SELECT item_id FROM library_fts WHERE library_fts MATCH ?))")
            like = f"%{search}%"
            fts_phrase = '"' + search.replace('"', '""') + '"'
            params.extend([like, like, like, like, like, like, like, like, like, fts_phrase])
        display_order = "COALESCE(NULLIF(i.display_title, ''), i.source_title, i.title) COLLATE NOCASE"
        order = {"recent": "i.modified_ns DESC", "name": f"{display_order} ASC", "id": "CAST(COALESCE(i.external_id, '0') AS INTEGER) ASC", "rating": f"i.rating DESC, {display_order} ASC", "size": "i.total_bytes DESC", "pages": "i.page_count DESC"}.get(sort, "i.modified_ns DESC")
        where_sql = " AND ".join(where)
        count = self.db.execute(f"SELECT COUNT(*) AS count FROM library_items i WHERE {where_sql}", tuple(params)).fetchone()["count"]
        rows = self.db.execute(f"SELECT i.* FROM library_items i WHERE {where_sql} ORDER BY {order} LIMIT ? OFFSET ?", tuple(params) + (limit, page * limit)).fetchall()
        aggregate = self.db.execute(
            f"SELECT COALESCE(SUM(i.page_count), 0) AS pages, COALESCE(SUM(CASE WHEN json_array_length(i.issues_json) > 0 AND i.issue_ignored = 0 THEN 1 ELSE 0 END), 0) AS issues FROM library_items i WHERE {where_sql}",
            tuple(params),
        ).fetchone()
        return {
            "items": [self.item_json(row) for row in rows],
            "total": count,
            "page": page,
            "limit": limit,
            "pages": (count + limit - 1) // limit if count else 0,
            "stats": {"items": count, "pages": int(aggregate["pages"] or 0), "issues": int(aggregate["issues"] or 0)},
        }

    def backup(self) -> dict[str, Any]:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path = BACKUP_DIR / f"library-backup-{timestamp}.json"
        with self.db.transaction() as connection:
            tables = {table: [as_dict(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()] for table in BACKUP_TABLES}
        # Pairing capacity is device-local security state. A normal library
        # backup must not roll it back while the current paired devices remain.
        tables["meta"] = [row for row in tables["meta"] if row.get("key") != "max_paired_devices"]
        checksum_source = json.dumps(tables, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=json_default)
        payload = {
            "version": 2,
            "created_at": utc_now(),
            "summary": {"items": len(tables["library_items"]), "tags": len(tables["tags"]), "tasks": len(tables["tasks"])},
            "checksum": hashlib.sha256(checksum_source.encode("utf-8")).hexdigest(),
            "tables": tables,
        }
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, default=json_default)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        return {"path": str(path), "created_at": payload["created_at"], "summary": payload["summary"]}

    def read_backup(self, path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(f"备份文件无法读取：{error}") from error
        if not isinstance(payload, dict) or payload.get("version") not in {1, 2}:
            raise ValueError("备份版本无效")
        tables = payload.get("tables")
        if not isinstance(tables, dict) or not BACKUP_REQUIRED_TABLES.issubset(tables):
            raise ValueError("备份缺少必要数据表")
        for table in BACKUP_TABLES:
            rows = tables.get(table, [])
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError(f"备份表 {table} 的数据格式无效")
            allowed_columns = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})").fetchall()}
            if any(not set(row).issubset(allowed_columns) for row in rows):
                raise ValueError(f"备份表 {table} 包含未知字段")
        if payload["version"] == 2:
            checksum_source = json.dumps(tables, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=json_default)
            expected = hashlib.sha256(checksum_source.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(str(payload.get("checksum", "")), expected):
                raise ValueError("备份校验失败，文件可能不完整")
        return payload

    def restore_preview(self, path: Path) -> dict[str, Any]:
        payload = self.read_backup(path)
        return {"created_at": payload.get("created_at"), "version": payload.get("version"), "summary": payload.get("summary", {})}

    def restore(self, path: Path) -> dict[str, Any]:
        payload = self.read_backup(path)
        tables = payload.get("tables", {})
        with self.maintenance_lock:
            active = self.db.execute("SELECT COUNT(*) AS count FROM tasks WHERE status IN ('waiting', 'running')").fetchone()["count"]
            if active:
                raise ValueError("仍有后台任务运行，完成或取消后才能恢复备份")
            current_max_devices = self.auth.max_devices() if hasattr(self, "auth") else None
            pre_restore = self.backup()
            with self.db.transaction() as connection:
                for table in BACKUP_DELETE_ORDER:
                    connection.execute(f"DELETE FROM {table}")
                for table in BACKUP_TABLES:
                    rows = [dict(row) for row in tables.get(table, [])]
                    if table == "meta":
                        rows = [row for row in rows if row.get("key") != "max_paired_devices"]
                    for row in rows:
                        if table == "tasks" and row.get("status") in {"waiting", "running"}:
                            row.update(status="failed", error="备份恢复后任务不会自动续跑，请重试", finished_at=utc_now(), updated_at=utc_now())
                    if not rows:
                        continue
                    columns = list(rows[0].keys())
                    if any(set(row) != set(columns) for row in rows):
                        raise ValueError(f"备份表 {table} 的字段不一致")
                    placeholders = ",".join("?" for _ in columns)
                    connection.executemany(f"INSERT INTO {table}({','.join(columns)}) VALUES ({placeholders})", [tuple(row.get(column) for column in columns) for row in rows])
                if current_max_devices is not None:
                    connection.execute("INSERT INTO meta(key, value) VALUES('max_paired_devices', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(current_max_devices),))
                connection.execute("DELETE FROM library_fts")
                for row in connection.execute("SELECT id, title, source_title, display_title, root_relpath, external_id, note, author_text FROM library_items").fetchall():
                    tags = connection.execute("SELECT t.name, t.canonical_name FROM tags t JOIN item_tags it ON it.tag_id=t.id WHERE it.item_id=?", (row["id"],)).fetchall()
                    content = " ".join([row["id"], row["title"], row["source_title"] or "", row["display_title"] or "", row["root_relpath"], row["external_id"] or "", row["note"], row["author_text"]] + [f"{tag['name']} {tag['canonical_name']}" for tag in tags])
                    connection.execute("INSERT INTO library_fts(item_id, content) VALUES (?, ?)", (row["id"], content))
        scan_task = None
        if hasattr(self, "start_scan") and hasattr(self, "scan_request_lock"):
            scan_task = self.start_scan(force=True)
        return {"created_at": payload.get("created_at"), "version": payload.get("version"), "summary": payload.get("summary", {}), "pre_restore_backup": pre_restore.get("path"), "scan_task_id": scan_task}


class Handler(BaseHTTPRequestHandler):
    server_version = "JMComicWebUI/0.1"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.address_string(), format % args)

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            server = getattr(self, "server", None)
            app = getattr(server, "app", None)
            if app is not None:
                app.db.close()

    def send_json(self, payload: Any, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=json_default).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_redirect(self, location: str, code: int = 302) -> None:
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def client_ip(self) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
        return ipaddress.ip_address(self.client_address[0].split("%", 1)[0])

    def is_loopback(self) -> bool:
        return self.client_ip().is_loopback

    def network_allowed(self) -> bool:
        address = self.client_ip()
        return any(address.version == network.version and address in network for network in self.app.allowed_networks)

    def cookie_token(self) -> str | None:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def authenticated_device(self, touch: bool = True) -> dict[str, Any] | None:
        return self.app.auth.authenticate(self.cookie_token(), touch=touch)

    def origin_valid(self) -> bool:
        origin = self.headers.get("Origin", "")
        host_header = self.headers.get("Host", "")
        parsed = urlparse(origin)
        if not origin or parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        try:
            host = urlparse(f"//{host_header}")
            host_port = host.port
            origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
            service_port = int(self.server.server_address[1])
        except (TypeError, ValueError):
            return False
        if host_port != service_port or origin_port != service_port:
            return False
        host_name = host.hostname.lower() if host.hostname else ""
        origin_name = parsed.hostname.lower()
        if host_name != origin_name or not self._trusted_host(host_name):
            return False
        return True

    def _trusted_host(self, hostname: str) -> bool:
        if hostname == "localhost":
            return True
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            return False
        if address.is_loopback:
            return True
        return any(address.version == network.version and address in network for network in self.app.allowed_networks)

    @staticmethod
    def normalized_path(path: str) -> str:
        decoded = unquote(path.split("?", 1)[0])
        return "/" + posixpath.normpath("/" + decoded.lstrip("/")).lstrip("/")

    def csrf_valid(self) -> bool:
        supplied = self.headers.get("X-CSRF-Token", "")
        if self.is_loopback():
            return bool(supplied and hmac.compare_digest(supplied, self.app.auth.local_csrf()))
        token = self.cookie_token()
        return bool(token and supplied and hmac.compare_digest(supplied, self.app.auth.csrf_for(token)))

    def route_is_public(self, path: str) -> bool:
        return path in {"/pair.html", "/src/pair.js", "/styles.css", "/manifest.webmanifest", "/api/auth/status", "/api/auth/pair"} or path.startswith("/icons/")

    def route_is_admin(self, path: str) -> bool:
        normalized = "/" + posixpath.normpath("/" + path.lstrip("/")).lstrip("/")
        return normalized.startswith("/api/auth/admin/") or normalized in {"/admin.html", "/src/admin.js"}

    def authorize(self, path: str, write: bool = False) -> bool:
        path = self.normalized_path(path)
        if not self.network_allowed():
            self.send_error_json("当前设备不在允许的局域网范围内", 403)
            return False
        # Normalize once and check admin paths before the public icon prefix.
        # This prevents /icons/../admin.html from becoming public.
        if self.route_is_admin(path):
            if not self.is_loopback():
                self.send_error_json("设备管理仅允许从 Mac 本机打开", 403)
                return False
            if write and (not self.origin_valid() or not self.csrf_valid()):
                self.send_error_json("Mac 本机管理请求缺少有效的来源或 CSRF 凭证", 403)
                return False
            return True
        if self.route_is_public(path):
            if write and not self.origin_valid():
                self.send_error_json("请求来源校验失败", 403)
                return False
            return True
        if self.is_loopback():
            if write and (not self.origin_valid() or not self.csrf_valid()):
                self.send_error_json("Mac 本机写入请求缺少有效的来源或 CSRF 凭证", 403)
                return False
            return True
        if not self.authenticated_device():
            if not path.startswith("/api/") and not path.startswith("/media/"):
                next_path = quote(self.path if self.path.startswith("/") else "/", safe="")
                self.send_redirect(f"/pair.html?next={next_path}")
            else:
                self.send_error_json("设备尚未配对", 401)
            return False
        if write and (not self.origin_valid() or not self.csrf_valid()):
            self.send_error_json("写入请求缺少有效的来源或 CSRF 凭证", 403)
            return False
        return True

    def send_error_json(self, message: str, code: int = 400) -> None:
        self.send_json({"error": message}, code)

    def body_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 1024 * 1024:
            raise ValueError("JSON 请求体不能超过 1 MB")
        raw = self.rfile.read(length) if length else b"{}"
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return value

    def body_multipart_file(self) -> tuple[str, bytes]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_IMPORT_BYTES + 1024 * 1024:
            raise ValueError(f"上传文件不能超过 {MAX_IMPORT_BYTES // 1024 // 1024} MB")
        content_type = self.headers.get("Content-Type", "")
        match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type, re.I)
        if not match:
            raise ValueError("上传请求缺少 multipart 边界")
        boundary = (match.group(1) or match.group(2)).encode("utf-8")
        raw = self.rfile.read(length)
        marker = b"--" + boundary
        for part in raw.split(marker)[1:]:
            if part.startswith(b"--"):
                continue
            # Safari may emit an extra blank line before the part headers. Do
            # not use strip() here: it can remove valid leading/trailing bytes
            # from an uploaded binary file.
            part = part.lstrip(b"\r\n")
            headers, separator, body = part.partition(b"\r\n\r\n")
            if not separator:
                continue
            disposition = re.search(rb"Content-Disposition:\s*form-data;([^\r\n]*)", headers, re.I)
            if not disposition:
                continue
            parameters = disposition.group(1).decode("utf-8", "replace")
            name_match = re.search(r'(?:^|;)\s*name="([^"]*)"', parameters, re.I)
            if not name_match or name_match.group(1) != "file":
                continue
            filename_match = re.search(r'(?:^|;)\s*filename="([^"]*)"', parameters, re.I)
            filename_star_match = re.search(r'(?:^|;)\s*filename\*=UTF-8\'\'([^;\s]*)', parameters, re.I)
            filename = filename_match.group(1) if filename_match else (filename_star_match.group(1) if filename_star_match else "titles.xlsx")
            # The delimiter's CRLF belongs to the multipart framing, not the
            # xlsx payload. Remove only that framing suffix.
            if body.endswith(b"\r\n"):
                body = body[:-2]
            return Path(filename.replace("\\", "/")).name or "titles.xlsx", body
        raise ValueError("上传请求中没有找到 Excel 文件")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if not self.authorize(parsed.path):
                return
            if parsed.path.startswith("/api/"):
                self.api_get(parsed.path, parse_qs(parsed.query))
            elif parsed.path.startswith("/media/"):
                self.media_get(parsed.path)
            else:
                self.static_get(parsed.path)
        except ValueError as error:
            self.send_error_json(str(error), 400)
        except Exception:
            LOGGER.exception("GET 请求失败 path=%s", self.path)
            self.send_error_json("服务暂时无法完成请求", 500)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            if not self.authorize(parsed.path, write=True):
                return
            if not parsed.path.startswith("/api/"):
                self.send_error_json("Not found", 404)
                return
            self.api_post(parsed.path)
        except ValueError as error:
            self.send_error_json(str(error), 400)
        except Exception:
            LOGGER.exception("POST 请求失败 path=%s", self.path)
            self.send_error_json("服务暂时无法完成请求", 500)

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        try:
            if not self.authorize(parsed.path, write=True):
                return
            if parsed.path.startswith("/api/library/"):
                item_id = unquote(parsed.path.rsplit("/", 1)[-1])
                data = self.body_json()
                if "cover_page" in data:
                    if len(data) != 1:
                        raise ValueError("封面页码需要单独保存")
                    self.send_json(self.app.update_cover(item_id, data["cover_page"]))
                    return
                allowed = {"note", "rating", "hidden", "issue_ignored", "reading_direction", "spread_cover_single", "display_title", "reading_layout", "reading_layout_locked"}
                updates = {key: data[key] for key in allowed if key in data}
                if "rating" in updates:
                    try:
                        updates["rating"] = int(updates["rating"])
                    except (TypeError, ValueError) as error:
                        raise ValueError("评分必须是 0–6 的整数") from error
                    if updates["rating"] not in range(0, 7):
                        raise ValueError("评分必须是 0–6 的整数")
                if "note" in updates:
                    updates["note"] = str(updates["note"])[:4000]
                for boolean_field, label in (("hidden", "隐藏"), ("issue_ignored", "问题忽略")):
                    if boolean_field in updates:
                        if not isinstance(updates[boolean_field], bool):
                            raise ValueError(f"{label}必须是布尔值")
                        updates[boolean_field] = int(updates[boolean_field])
                if "display_title" in updates:
                    updates["display_title"] = str(updates["display_title"]).strip()
                    if len(updates["display_title"]) > MAX_DISPLAY_TITLE_LENGTH:
                        raise ValueError(f"显示名称不能超过 {MAX_DISPLAY_TITLE_LENGTH} 字")
                    updates["display_title_source"] = "manual" if updates["display_title"] else "original"
                    updates["display_title_updated_at"] = utc_now() if updates["display_title"] else None
                if "reading_direction" in updates:
                    updates["reading_direction"] = str(updates["reading_direction"])
                    if updates["reading_direction"] not in {"inherit", "ltr", "rtl"}:
                        raise ValueError("阅读方向必须是 inherit、ltr 或 rtl")
                if "spread_cover_single" in updates:
                    if not isinstance(updates["spread_cover_single"], bool):
                        raise ValueError("封面单独显示必须是布尔值")
                    updates["spread_cover_single"] = int(updates["spread_cover_single"])
                if "reading_layout" in updates:
                    if updates["reading_layout"] not in {"paged", "vertical"}:
                        raise ValueError("阅读布局必须是 paged 或 vertical")
                    updates["reading_layout_source"] = "manual"
                if "reading_layout_locked" in updates:
                    if not isinstance(updates["reading_layout_locked"], bool):
                        raise ValueError("阅读布局锁定必须是布尔值")
                    updates["reading_layout_locked"] = int(updates["reading_layout_locked"])
                if not updates:
                    raise ValueError("没有可保存的字段")
                updates["updated_at"] = utc_now()
                if not self.app.db.execute("SELECT 1 FROM library_items WHERE id = ?", (item_id,)).fetchone():
                    self.send_error_json("找不到漫画", 404)
                    return
                assignments = ", ".join(f"{key} = ?" for key in updates)
                self.app.db.execute(f"UPDATE library_items SET {assignments} WHERE id = ?", tuple(updates.values()) + (item_id,))
                self.app.db.commit()
                row = self.app.db.execute("SELECT * FROM library_items WHERE id = ?", (item_id,)).fetchone()
                if not row:
                    self.send_error_json("找不到漫画", 404)
                    return
                self.app.rebuild_fts(item_id)
                self.app.db.commit()
                self.send_json(self.app.item_json(row))
                return
            self.send_error_json("Not found", 404)
        except ValueError as error:
            self.send_error_json(str(error), 400)
        except Exception:
            LOGGER.exception("PATCH 请求失败 path=%s", self.path)
            self.send_error_json("服务暂时无法完成请求", 500)

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        try:
            if not self.authorize(parsed.path, write=True):
                return
            if parsed.path == "/api/auth/admin/settings/max-devices":
                data = self.body_json()
                value = data.get("max_devices")
                try:
                    maximum = self.app.auth.set_max_devices(value)
                except DeviceCapacityError as error:
                    self.send_error_json(str(error), 409)
                    return
                self.send_json({"ok": True, "max_devices": maximum, "active_devices": self.app.auth.active_device_count()})
                return
            match = re.fullmatch(r"/api/library/([^/]+)/progress", parsed.path)
            if not match:
                self.send_error_json("Not found", 404)
                return
            item_id = unquote(match.group(1))
            data = self.body_json()
            layout = data.get("layout")
            book_id = data.get("book_id")
            page_index = data.get("page_index")
            anchor_offset = data.get("anchor_offset")
            if layout not in {"paged", "vertical"}:
                raise ValueError("阅读布局必须是 paged 或 vertical")
            if not isinstance(book_id, str):
                raise ValueError("章节编号必须是字符串")
            if isinstance(page_index, bool) or not isinstance(page_index, int):
                raise ValueError("页码必须是整数")
            if isinstance(anchor_offset, bool) or not isinstance(anchor_offset, (int, float)) or not float("-inf") < float(anchor_offset) < float("inf"):
                raise ValueError("锚点偏移必须是有限数值")
            if not -1 <= float(anchor_offset) <= 1:
                raise ValueError("锚点偏移必须在 -1 到 1 之间")
            if not self.app.db.execute("SELECT 1 FROM library_items WHERE id = ?", (item_id,)).fetchone():
                self.send_error_json("找不到漫画", 404)
                return
            page = self.app.db.execute("SELECT page_index FROM pages WHERE item_id = ? AND page_index = ?", (item_id, page_index)).fetchone()
            if not page:
                raise ValueError("页码不属于该作品")
            item = self.app.item_json(self.app.db.execute("SELECT * FROM library_items WHERE id = ?", (item_id,)).fetchone(), True)
            actual_book = next((entry["book_id"] for entry in item["pages"] if entry["page_index"] == page_index), "")
            if book_id and book_id != actual_book:
                raise ValueError("章节与页码不匹配")
            now = utc_now()
            self.app.db.execute(
                "INSERT INTO reading_progress(item_id, layout, book_id, page_index, anchor_offset, updated_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(item_id) DO UPDATE SET layout=excluded.layout, book_id=excluded.book_id, page_index=excluded.page_index, anchor_offset=excluded.anchor_offset, updated_at=excluded.updated_at",
                (item_id, layout, actual_book, page_index, float(anchor_offset), now),
            )
            self.app.db.commit()
            self.send_json({"item_id": item_id, "layout": layout, "book_id": actual_book, "page_index": page_index, "anchor_offset": float(anchor_offset), "updated_at": now})
        except ValueError as error:
            self.send_error_json(str(error), 400)
        except Exception:
            LOGGER.exception("PUT 请求失败 path=%s", self.path)
            self.send_error_json("服务暂时无法完成请求", 500)

    def api_get(self, path: str, query: dict[str, list[str]]) -> None:
        if path == "/api/auth/status":
            if self.is_loopback():
                self.send_json({
                    "authenticated": True,
                    "device": {"device_id": "loopback", "device_name": "Mac 本机"},
                    "pairing_open": self.app.auth.current_pin() is not None,
                    "csrf_token": self.app.auth.local_csrf(),
                    "platform": sys.platform,
                    "lan_restart_supported": sys.platform == "darwin" and LAN_RESTART_SCRIPT.is_file(),
                })
                return
            token = self.cookie_token()
            device = self.app.auth.authenticate(token, touch=False)
            self.send_json({
                "authenticated": bool(device),
                "device": device,
                "pairing_open": self.app.auth.current_pin() is not None,
                "csrf_token": self.app.auth.csrf_for(token) if token and device else None,
                "platform": sys.platform,
                "lan_restart_supported": sys.platform == "darwin" and LAN_RESTART_SCRIPT.is_file(),
            })
            return
        if path == "/api/auth/admin/status":
            active = self.app.auth.active_device_count()
            maximum = self.app.auth.max_devices()
            available = active < maximum
            self.send_json({
                "service": self.app.service_status(self.server),
                "pairing": {
                    "pin": self.app.auth.current_pin() if available else None,
                    "open": bool(available and self.app.auth.current_pin()),
                    "active_devices": active,
                    "max_devices": maximum,
                    "capacity_available": available,
                },
                "devices": self.app.auth.list_devices(),
            })
            return
        artifact_match = re.fullmatch(r"/api/tasks/([0-9a-f]+)/artifact", path)
        if artifact_match:
            row = self.app.db.execute("SELECT artifact_path, status FROM tasks WHERE id = ?", (artifact_match.group(1),)).fetchone()
            if not row or row["status"] != "completed" or not row["artifact_path"]:
                self.send_error_json("导出文件尚未就绪", 404)
                return
            target = Path(row["artifact_path"]).resolve()
            try:
                target.relative_to(EXPORTS_DIR.resolve())
            except ValueError:
                self.send_error_json("导出文件路径无效", 403)
                return
            if not target.is_file():
                self.send_error_json("导出文件不存在", 404)
                return
            self.send_file(target, "application/x-7z-compressed", cache=False, download_name=target.name)
            return
        if path == "/api/library/titles/export":
            content, filename = self.app.title_export()
            self.send_xlsx(content, filename)
            return
        if path == "/api/library":
            self.send_json(self.app.list_library(query))
            return
        progress_match = re.fullmatch(r"/api/library/([^/]+)/progress", path)
        if progress_match:
            item_id = unquote(progress_match.group(1))
            if not self.app.db.execute("SELECT 1 FROM library_items WHERE id = ?", (item_id,)).fetchone():
                self.send_error_json("找不到漫画", 404)
                return
            row = self.app.db.execute("SELECT item_id, layout, book_id, page_index, anchor_offset, updated_at FROM reading_progress WHERE item_id = ?", (item_id,)).fetchone()
            self.send_json(as_dict(row) if row else {})
            return
        if path.startswith("/api/library/"):
            item_id = unquote(path.rsplit("/", 1)[-1])
            row = self.app.db.execute("SELECT * FROM library_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                self.send_error_json("找不到漫画", 404)
                return
            self.send_json(self.app.item_json(row, True))
            return
        if path == "/api/tags":
            rows = self.app.db.execute("SELECT id, name, canonical_name, kind, source, status, (SELECT COUNT(*) FROM item_tags it WHERE it.tag_id=tags.id) AS item_count, (SELECT COUNT(*) FROM item_tags it WHERE it.tag_id=tags.id AND it.source='manual') AS manual_count FROM tags ORDER BY kind, canonical_name").fetchall()
            self.send_json({"tags": [as_dict(row) for row in rows]})
            return
        if path == "/api/aliases":
            rows = self.app.db.execute("SELECT alias, canonical_name, kind FROM aliases ORDER BY canonical_name, alias").fetchall()
            self.send_json({"aliases": [as_dict(row) for row in rows]})
            return
        if path == "/api/tasks":
            # Query filters keep the task center useful after many background scans.
            # Invalid values are rejected instead of silently returning a misleading list.
            query = parse_qs(urlparse(self.path).query)
            status = query.get("status", [""])[0]
            kind = query.get("kind", [""])[0]
            if status not in {"", "waiting", "running", "completed", "failed", "cancelled"}:
                raise ValueError("任务状态无效")
            if kind not in {"", "scan", "download", "export"}:
                raise ValueError("任务类型无效")
            where: list[str] = []
            params: list[str] = []
            if status:
                where.append("status = ?")
                params.append(status)
            if kind:
                where.append("kind = ?")
                params.append(kind)
            where_sql = f"WHERE {' AND '.join(where)}" if where else ""
            rows = self.app.db.execute(f"SELECT * FROM tasks {where_sql} ORDER BY created_at DESC LIMIT 100", tuple(params)).fetchall()
            self.send_json({"tasks": [{**as_dict(row), "params": json.loads(row["params_json"]), "cancel_requested": bool(row["cancel_requested"])} for row in rows]})
            return
        if path == "/api/scan/status":
            last = self.app.db.execute("SELECT value FROM meta WHERE key = 'last_scan_at'").fetchone()
            running = self.app.db.execute("SELECT * FROM tasks WHERE kind='scan' AND status IN ('waiting','running') ORDER BY created_at DESC LIMIT 1").fetchone()
            self.send_json({"last_scan_at": last["value"] if last else None, "task": as_dict(running) if running else None})
            return
        if path == "/api/backups":
            backups = []
            for path_item in sorted(BACKUP_DIR.glob("*.json"), reverse=True):
                try:
                    backups.append({"path": str(path_item), "valid": True, **self.app.restore_preview(path_item)})
                except Exception as error:
                    LOGGER.warning("备份无效 path=%s error=%s", path_item, error)
                    backups.append({"path": str(path_item), "valid": False, "created_at": None, "summary": {}, "error": "备份文件无效，无法恢复"})
            self.send_json({"backups": backups})
            return
        if path == "/api/discover":
            self.send_json({"items": self.discover_candidates()})
            return
        if path == "/api/downloads/recent":
            rows = self.app.db.execute("SELECT params_json FROM tasks WHERE kind='download' ORDER BY created_at DESC LIMIT 300").fetchall()
            seen: dict[str, str] = {}
            for row in rows:
                try:
                    params = json.loads(row["params_json"])
                except ValueError:
                    continue
                external_id = str(params.get("external_id", ""))
                if not external_id or external_id in seen:
                    continue
                seen[external_id] = str(params.get("title", "")) or f"JM{external_id}"
            self.send_json({"items": [{"id": key, "title": value} for key, value in seen.items()][:20]})
            return
        if path == "/api/incoming":
            self.send_json({"items": self.app.list_incoming()})
            return
        self.send_error_json("Not found", 404)

    def discover_candidates(self) -> list[dict[str, Any]]:
        return self.app.discover_service.resolve_three()

    def api_post(self, path: str) -> None:
        if path == "/api/auth/pair":
            data = self.body_json()
            try:
                result = self.app.auth.pair(self.client_address[0], str(data.get("pin", "")), str(data.get("device_name", "")))
            except PermissionError as error:
                self.send_error_json(str(error), 429)
                return
            except (LookupError, DeviceCapacityError) as error:
                self.send_error_json(str(error), 409)
                return
            except ValueError as error:
                self.send_json({"error": str(error), "remaining_attempts": getattr(error, "remaining_attempts", 0)}, 401)
                return
            body = json.dumps({key: value for key, value in result.items() if key != "token"}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Set-Cookie", f"{COOKIE_NAME}={result['token']}; Path=/; HttpOnly; SameSite=Strict; Max-Age=315360000")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/auth/logout":
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Set-Cookie", f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/auth/admin/lan/start":
            try:
                code, payload = self.app.request_lan_restart(self.server)
            except LanRestartConflict as error:
                self.send_error_json(str(error), 409)
                return
            except LanAddressError as error:
                self.send_error_json(str(error), 422)
                return
            self.send_json(payload, code)
            return
        if path == "/api/auth/admin/lan/stop":
            try:
                code, payload = self.app.request_local_restart(self.server)
            except LanRestartConflict as error:
                self.send_error_json(str(error), 409)
                return
            self.send_json(payload, code)
            return
        if path == "/api/auth/admin/regenerate":
            try:
                generated = self.app.auth.regenerate_pin()
            except DeviceCapacityError as error:
                self.send_error_json(str(error), 409)
                return
            self.send_json({"pin": generated})
            return
        revoke_match = re.fullmatch(r"/api/auth/admin/devices/([0-9a-f]+)/revoke", path)
        if revoke_match:
            self.send_json({"ok": self.app.auth.revoke(revoke_match.group(1)), "active_devices": self.app.auth.active_device_count()})
            return
        if path == "/api/library/titles/import/preview":
            filename, raw = self.body_multipart_file()
            self.send_json(self.app.preview_title_import(filename, raw))
            return
        if path == "/api/library/titles/import/confirm":
            data = self.body_json()
            token = str(data.get("import_token", "")).strip()
            if not token:
                raise ValueError("缺少导入预览令牌")
            self.send_json(self.app.confirm_title_import(token))
            return
        if path == "/api/scan":
            data = self.body_json()
            raw_names = data.get("changed_names")
            changed_names: set[str] | None = None
            if raw_names is not None:
                if not isinstance(raw_names, list):
                    raise ValueError("changed_names 必须是数组")
                changed_names = set()
                for raw_name in raw_names:
                    name = str(raw_name)
                    if not name or name.startswith(".") or Path(name).name != name or "/" in name or "\\" in name:
                        raise ValueError("扫描目录名无效")
                    target = (DOWNLOADS_DIR / name).resolve()
                    if not self.app.is_allowed_library_path(target) or not target.is_dir():
                        raise ValueError(f"扫描目录不存在：{name}")
                    changed_names.add(name)
            self.send_json({"task_id": self.app.start_scan(changed_names, force=bool(data.get("force", False)))})
            return
        if path.startswith("/api/library/") and path.endswith("/rescan"):
            parts = path.split("/")
            item_id = unquote(parts[3]) if len(parts) > 3 else ""
            row = self.app.db.execute("SELECT root_relpath FROM library_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                self.send_error_json("找不到漫画", 404)
                return
            root = (DOWNLOADS_DIR / row["root_relpath"]).resolve()
            if not self.app.is_allowed_library_path(root) or root.parent != DOWNLOADS_DIR.resolve() or not root.is_dir():
                raise ValueError("漫画目录不可用")
            self.send_json({"task_id": self.app.start_scan({root.name}, force=True)})
            return
        if path == "/api/export":
            data = self.body_json()
            item_ids = [str(value) for value in data.get("item_ids", [])]
            if not item_ids:
                raise ValueError("请选择至少一本漫画")
            self.send_json({"task_id": self.app.start_export(item_ids)})
            return
        if path == "/api/backup":
            self.send_json(self.app.backup())
            return
        if path == "/api/backup/restore":
            data = self.body_json()
            raw_path = Path(str(data.get("path", ""))).resolve()
            if not raw_path.is_file() or raw_path.parent != BACKUP_DIR.resolve():
                raise ValueError("备份文件必须位于 Web UI 的 backups 目录")
            if not data.get("confirm"):
                self.send_json({"preview": self.app.restore_preview(raw_path), "requires_confirmation": True})
            else:
                self.send_json({"restored": self.app.restore(raw_path)})
            return
        if path.startswith("/api/tasks/"):
            parts = path.split("/")
            task_id = parts[3] if len(parts) > 3 else ""
            action = parts[4] if len(parts) > 4 else ""
            if action == "cancel":
                self.send_json({"ok": self.app.cancel_task(task_id)})
                return
            if action == "retry":
                new_task = self.app.retry_task(task_id)
                if not new_task:
                    raise ValueError("当前任务不能重试")
                self.send_json({"task_id": new_task})
                return
            if action == "reveal":
                row = self.app.db.execute("SELECT artifact_path FROM tasks WHERE id=?", (task_id,)).fetchone()
                artifact = Path(row["artifact_path"]).resolve() if row and row["artifact_path"] else None
                if not artifact or artifact.parent != EXPORTS_DIR.resolve() or not artifact.exists():
                    raise ValueError("找不到导出文件")
                subprocess.Popen(reveal_command(artifact))
                self.send_json({"ok": True})
                return
        if path == "/api/tasks/cleanup":
            data = self.body_json()
            kind = str(data.get("kind", "")).strip() or None
            self.send_json({"removed": self.app.cleanup_tasks(kind)})
            return
        if path == "/api/discover/download":
            data = self.body_json()
            external_id = str(data.get("external_id", "")).strip()
            title = str(data.get("title", "")).strip() or f"JM{external_id}"
            if not external_id.isdigit():
                raise ValueError("JM 编号必须是数字")
            self.send_json({"task_id": self.app.start_download(external_id, title)})
            return
        if path == "/api/discover/not-recommended":
            data = self.body_json()
            external_id = str(data.get("external_id", "")).strip()
            title = str(data.get("title", f"JM{external_id}")).strip()
            if not external_id.isdigit():
                raise ValueError("JM 编号必须是数字")
            self.app.db.execute(
                "INSERT INTO recommendations(external_id, title, status) VALUES (?, ?, 'not_recommended') ON CONFLICT(external_id) DO UPDATE SET title=excluded.title, status='not_recommended'",
                (external_id, title),
            )
            self.app.db.commit()
            self.send_json({"ok": True})
            return
        if path == "/api/library/bulk-tags":
            data = self.body_json()
            item_ids = [str(value) for value in data.get("item_ids", [])]
            name = str(data.get("name", "")).strip()
            kind = str(data.get("kind", "topic")).strip() or "topic"
            if not item_ids or not name:
                raise ValueError("请选择漫画并填写标签")
            with self.app.db.transaction() as connection:
                connection.execute("INSERT OR IGNORE INTO tags(name, canonical_name, kind, source) VALUES (?, ?, ?, 'manual')", (name, name, kind))
                tag = connection.execute("SELECT id FROM tags WHERE canonical_name=? AND kind=?", (name, kind)).fetchone()
                for item_id in item_ids:
                    connection.execute("INSERT OR REPLACE INTO item_tags(item_id, tag_id, source, locked, confidence) VALUES (?, ?, 'manual', 1, 1)", (item_id, tag["id"]))
            for item_id in item_ids:
                self.app.rebuild_fts(item_id)
            self.app.db.commit()
            self.send_json({"ok": True, "count": len(item_ids)})
            return
        if path == "/api/aliases":
            data = self.body_json()
            alias = str(data.get("alias", "")).strip()
            canonical = str(data.get("canonical_name", "")).strip()
            kind = str(data.get("kind", "topic")).strip() or "topic"
            if not alias or not canonical:
                raise ValueError("别名和规范标签不能为空")
            self.app.db.execute("INSERT OR REPLACE INTO aliases(alias, canonical_name, kind) VALUES (?, ?, ?)", (alias, canonical, kind))
            self.app.db.commit()
            self.app.start_scan({path.name for path in DOWNLOADS_DIR.iterdir() if path.is_dir() and not path.name.startswith('.')})
            self.send_json({"ok": True, "alias": alias, "canonical_name": canonical, "kind": kind})
            return
        if path.startswith("/api/library/") and path.endswith("/tags"):
            item_id = unquote(path.split("/")[3])
            data = self.body_json()
            name = str(data.get("name", "")).strip()
            kind = str(data.get("kind", "topic")).strip() or "topic"
            if not name:
                raise ValueError("标签不能为空")
            canonical = str(data.get("canonical_name", name)).strip() or name
            with self.app.db.transaction() as connection:
                connection.execute("INSERT OR IGNORE INTO tags(name, canonical_name, kind, source) VALUES (?, ?, ?, 'manual')", (name, canonical, kind))
                tag = connection.execute("SELECT id FROM tags WHERE canonical_name=? AND kind=?", (canonical, kind)).fetchone()
                connection.execute("INSERT OR REPLACE INTO item_tags(item_id, tag_id, source, locked, confidence) VALUES (?, ?, 'manual', 1, 1)", (item_id, tag["id"]))
            self.app.rebuild_fts(item_id)
            self.app.db.commit()
            self.send_json({"tags": self.app.item_tags(item_id)})
            return
        if path.startswith("/api/library/") and path.endswith("/tags/remove"):
            item_id = unquote(path.split("/")[3])
            data = self.body_json()
            tag_id = int(data.get("tag_id", 0))
            self.app.db.execute("DELETE FROM item_tags WHERE item_id=? AND tag_id=? AND source='manual'", (item_id, tag_id))
            self.app.rebuild_fts(item_id)
            self.app.db.commit()
            self.send_json({"tags": self.app.item_tags(item_id)})
            return
        if path == "/api/downloads/batch":
            data = self.body_json()
            raw_ids = data.get("ids")
            self.send_json(self.app.queue_download_batch(raw_ids))
            return
        self.send_error_json("Not found", 404)

    def media_get(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) == 4 and parts[2] == "thumb":
            item_id = unquote(parts[3])
            row = self.app.db.execute("SELECT id, cover_relpath, modified_ns, cover_fingerprint FROM library_items WHERE id=?", (item_id,)).fetchone()
            if not row or not row["cover_relpath"]:
                self.send_error_json("缩略图不存在", 404)
                return
            source = (DOWNLOADS_DIR / row["cover_relpath"]).resolve()
            if not self.app.is_allowed_library_path(source) or not source.is_file():
                self.send_error_json("书库文件不可用", 404)
                return
            version = row["cover_fingerprint"] or self.app.thumbnail_service.source_version(source)
            target = self.app.thumbnail_service.ensure_thumbnail(item_id, source, version)
            self.send_file(target, "image/jpeg", cache=True)
            return
        if len(parts) == 4 and parts[2] == "discover-cover":
            external_id = unquote(parts[3])
            if not external_id.isdigit() or not (1 <= int(external_id) <= 1_500_000):
                self.send_error_json("在线候选编号无效", 400)
                return
            target = (DISCOVER_COVER_DIR / f"{external_id}.jpg").resolve()
            try:
                target.relative_to(DISCOVER_COVER_DIR.resolve())
            except ValueError:
                self.send_error_json("封面路径无效", 400)
                return
            if not target.is_file():
                self.send_error_json("在线候选封面不存在", 404)
                return
            self.send_file(target, "image/jpeg", cache=True)
            return
        if len(parts) == 5 and parts[2] == "page":
            item_id = unquote(parts[3])
            try:
                page_index = int(parts[4])
            except ValueError:
                self.send_error_json("页码无效", 400)
                return
            row = self.app.db.execute("SELECT relpath FROM pages WHERE item_id=? AND page_index=?", (item_id, page_index)).fetchone()
            if not row:
                self.send_error_json("页面不存在", 404)
                return
            target = (DOWNLOADS_DIR / row["relpath"]).resolve()
            if not self.app.is_allowed_library_path(target) or not target.is_file():
                self.send_error_json("书库文件不可用", 404)
                return
            self.send_file(target, self.app.thumbnail_service.mime_type(target), cache=False)
            return
        if len(parts) == 5 and parts[2] == "page-thumb":
            item_id = unquote(parts[3])
            try:
                page_index = int(parts[4])
            except ValueError:
                self.send_error_json("页码无效", 400)
                return
            row = self.app.db.execute("SELECT relpath FROM pages WHERE item_id=? AND page_index=?", (item_id, page_index)).fetchone()
            if not row:
                self.send_error_json("页面不存在", 404)
                return
            source = (DOWNLOADS_DIR / row["relpath"]).resolve()
            if not self.app.is_allowed_library_path(source) or not source.is_file():
                self.send_error_json("书库文件不可用", 404)
                return
            version = self.app.thumbnail_service.source_version(source)
            target = self.app.thumbnail_service.ensure_thumbnail(f"{item_id}:page:{page_index}", source, version)
            self.send_file(target, "image/jpeg", cache=True)
            return
        self.send_error_json("Not found", 404)

    def send_file(self, path: Path, content_type: str, cache: bool, download_name: str | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "public, max-age=86400" if cache else "no-store")
        if download_name:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        with path.open("rb") as handle:
            shutil.copyfileobj(handle, self.wfile)

    def send_xlsx(self, content: bytes, filename: str) -> None:
        safe_filename = re.sub(r"[^\w.\-一-龥]", "_", filename) or "JM-titles.xlsx"
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.send_header("Content-Disposition", f'attachment; filename="{safe_filename}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def static_get(self, path: str) -> None:
        relative = "index.html" if path in {"", "/"} else path.lstrip("/")
        target = (FRONTEND_DIR / relative).resolve()
        try:
            target.relative_to(FRONTEND_DIR.resolve())
        except ValueError:
            self.send_error_json("Not found", 404)
            return
        if not target.is_file():
            self.send_error_json("Not found", 404)
            return
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_file(target, content_type, cache=False)


def serve() -> None:
    ensure_directories()
    instance_lock = DataDirectoryLock(DATA_DIR / ".instance.lock", f"pid={os.getpid()} host={HOST} port={PORT}")
    try:
        instance_lock.acquire()
    except InstanceAlreadyRunning as error:
        print(f"JMComic WebUI 未启动：{error}", file=sys.stderr)
        return
    handler = RotatingFileHandler(LOG_DIR / "webui.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app: App | None = None
    server: ThreadingHTTPServer | None = None
    try:
        app = App()
        server = ThreadingHTTPServer((HOST, PORT), Handler)
        server.app = app  # type: ignore[attr-defined]
        print(f"JMComic WebUI 已启动：http://{HOST}:{PORT}")
        print(f"允许网段：{ALLOWED_NETWORKS}")
        pin = app.auth.current_pin()
        print(f"配对 PIN：{pin}（首次成功配对前持续有效）" if pin else "配对状态：当前没有开放的 PIN")
        print(f"本机设备管理：http://127.0.0.1:{PORT}/admin.html")
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nJMComic WebUI 已停止")
    finally:
        if server is not None:
            server.server_close()
        if app is not None:
            app.tasks.shutdown(wait=True)
            app.scan_tasks.shutdown(wait=True)
            app.export_tasks.shutdown(wait=True)
            app.download_tasks.shutdown(wait=True)
            app.db.close()
        handler.close()
        instance_lock.release()


if __name__ == "__main__":
    serve()
