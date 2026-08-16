from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.services.scanner import utc_now


COOKIE_NAME = "jm_device"
MAX_PAIR_FAILURES = 5
DEFAULT_MAX_DEVICES = 2
MIN_MAX_DEVICES = 1
MAX_MAX_DEVICES = 20


class DeviceCapacityError(RuntimeError):
    """The configured number of active paired devices has been reached."""


@dataclass
class PairLimit:
    failures: int = 0
    blocked_until: float = 0


class AuthService:
    """Persistent one-use PIN pairing and revocable device sessions."""

    def __init__(self, db: Any, auth_dir: Path) -> None:
        self.db = db
        self.auth_dir = auth_dir
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        self.auth_dir.chmod(0o700)
        self.pin_path = auth_dir / "pairing.json"
        self.closed_path = auth_dir / "pairing.closed"
        self.secret_path = auth_dir / "session.key"
        self._lock = threading.RLock()
        self._limits: dict[str, PairLimit] = {}
        self._last_touch: dict[str, float] = {}
        self.secret = self._load_or_create_secret()
        self.ensure_pin()

    def _atomic_private_write(self, path: Path, content: bytes) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            path.chmod(0o600)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _load_or_create_secret(self) -> bytes:
        try:
            raw = self.secret_path.read_bytes()
            if len(raw) >= 32:
                return raw
        except FileNotFoundError:
            pass
        raw = secrets.token_bytes(32)
        self._atomic_private_write(self.secret_path, raw)
        return raw

    def ensure_pin(self) -> str | None:
        with self._lock:
            if not self.capacity_available():
                return None
            try:
                data = json.loads(self.pin_path.read_text(encoding="utf-8"))
                pin = str(data.get("pin", ""))
                if len(pin) == 4 and pin.isdigit():
                    return pin
            except (FileNotFoundError, OSError, ValueError):
                pass
            if self.closed_path.exists():
                return None
            return self.regenerate_pin()

    def regenerate_pin(self) -> str:
        with self._lock:
            if not self.capacity_available():
                raise DeviceCapacityError("已达到配对设备上限，请先撤销设备或提高上限")
            pin = f"{secrets.randbelow(10000):04d}"
            payload = json.dumps({"pin": pin, "created_at": utc_now()}, ensure_ascii=False).encode("utf-8")
            self._atomic_private_write(self.pin_path, payload)
            self.closed_path.unlink(missing_ok=True)
            self._limits.clear()
            return pin

    def current_pin(self) -> str | None:
        with self._lock:
            if not self.capacity_available():
                return None
            try:
                value = str(json.loads(self.pin_path.read_text(encoding="utf-8")).get("pin", ""))
            except (FileNotFoundError, OSError, ValueError):
                return None
            return value if len(value) == 4 and value.isdigit() else None

    def _digest(self, token: str) -> str:
        return hmac.new(self.secret, token.encode("ascii"), hashlib.sha256).hexdigest()

    def csrf_for(self, token: str) -> str:
        return hmac.new(self.secret, ("csrf:" + token).encode("ascii"), hashlib.sha256).hexdigest()

    def local_csrf(self) -> str:
        return hmac.new(self.secret, b"csrf:loopback", hashlib.sha256).hexdigest()

    def max_devices(self) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key = 'max_paired_devices'").fetchone()
        try:
            value = int(row["value"]) if row else DEFAULT_MAX_DEVICES
        except (TypeError, ValueError):
            return DEFAULT_MAX_DEVICES
        return value if MIN_MAX_DEVICES <= value <= MAX_MAX_DEVICES else DEFAULT_MAX_DEVICES

    def active_device_count(self) -> int:
        row = self.db.execute("SELECT COUNT(*) AS count FROM paired_devices WHERE revoked_at IS NULL").fetchone()
        return int(row["count"] if row else 0)

    def capacity_available(self) -> bool:
        return self.active_device_count() < self.max_devices()

    def set_max_devices(self, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("设备上限必须是 1–20 的整数")
        if not MIN_MAX_DEVICES <= value <= MAX_MAX_DEVICES:
            raise ValueError("设备上限必须在 1–20 之间")
        with self._lock:
            active = self.active_device_count()
            if value < active:
                raise DeviceCapacityError(f"当前有 {active} 台有效设备，请先撤销多余设备")
            self.db.execute(
                "INSERT INTO meta(key, value) VALUES('max_paired_devices', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(value),),
            )
            self.db.commit()
            if active >= value:
                self._atomic_private_write(self.closed_path, b"capacity\n")
                self.pin_path.unlink(missing_ok=True)
            return value

    def pair(self, client_ip: str, pin: str, device_name: str) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not self.capacity_available():
                raise DeviceCapacityError("已达到配对设备上限，请在 Mac 上调整后重试")
            limit = self._limits.setdefault(client_ip, PairLimit())
            if limit.blocked_until > now:
                wait = max(1, int(limit.blocked_until - now + 0.999))
                raise PermissionError(f"尝试过于频繁，请在 {wait} 秒后重试")
            current = self.current_pin()
            if current is None:
                raise LookupError("当前没有开放的配对 PIN，请在 Mac 上生成新 PIN")
            if not (len(pin) == 4 and pin.isdigit() and hmac.compare_digest(pin, current)):
                limit.failures += 1
                if limit.failures >= MAX_PAIR_FAILURES:
                    rounds = limit.failures - MAX_PAIR_FAILURES
                    limit.blocked_until = now + min(300, 30 * (2 ** min(rounds, 4)))
                remaining = max(0, MAX_PAIR_FAILURES - limit.failures)
                error = ValueError("PIN 不正确")
                error.remaining_attempts = remaining  # type: ignore[attr-defined]
                raise error

            token = secrets.token_urlsafe(48)
            device_id = uuid.uuid4().hex
            timestamp = utc_now()
            safe_name = (device_name.strip() or "未命名设备")[:80]
            # Consume the one-use PIN before committing the device. If the DB
            # write fails, restore a fresh PIN rather than allowing reuse.
            self._atomic_private_write(self.closed_path, b"paired\n")
            self.pin_path.unlink(missing_ok=True)
            try:
                self.db.execute(
                    "INSERT INTO paired_devices(device_id, device_name, token_hash, pairing_code, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (device_id, safe_name, self._digest(token), pin, timestamp, timestamp),
                )
                self.db.commit()
            except Exception:
                self.regenerate_pin()
                raise
            self._limits.clear()
            return {"device_id": device_id, "device_name": safe_name, "token": token, "csrf_token": self.csrf_for(token)}

    def authenticate(self, token: str | None, touch: bool = True) -> dict[str, Any] | None:
        if not token:
            return None
        row = self.db.execute(
            "SELECT device_id, device_name, created_at, last_seen_at FROM paired_devices WHERE token_hash = ? AND revoked_at IS NULL",
            (self._digest(token),),
        ).fetchone()
        if not row:
            return None
        if touch:
            now = time.monotonic()
            with self._lock:
                should_touch = now - self._last_touch.get(row["device_id"], 0) >= 60
                if should_touch:
                    self._last_touch[row["device_id"]] = now
            if should_touch:
                self.db.execute("UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?", (utc_now(), row["device_id"]))
                self.db.commit()
        return dict(row)

    def list_devices(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT device_id, device_name, pairing_code, created_at, last_seen_at, revoked_at FROM paired_devices ORDER BY created_at DESC"
        ).fetchall()
        return [dict(row) for row in rows]

    def revoke(self, device_id: str) -> bool:
        cursor = self.db.execute(
            "UPDATE paired_devices SET revoked_at = ? WHERE device_id = ? AND revoked_at IS NULL", (utc_now(), device_id)
        )
        self.db.commit()
        with self._lock:
            self._last_touch.pop(device_id, None)
        return cursor.rowcount > 0
