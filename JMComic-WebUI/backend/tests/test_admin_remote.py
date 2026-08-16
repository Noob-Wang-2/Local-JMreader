from __future__ import annotations

import ipaddress
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.app import App, Handler, LanRestartConflict
from backend.database import Database


class AdminRemoteTests(unittest.TestCase):
    def make_app(self, root: Path) -> App:
        app = App.__new__(App)
        app.db = Database(root / "library.db")
        app.allowed_networks = (
            ipaddress.ip_network("127.0.0.0/8"),
            ipaddress.ip_network("192.168.1.0/24"),
        )
        app.lan_restart_lock = threading.Lock()
        app.lan_restart_pending = False
        return app

    def test_authenticated_remote_device_cannot_reach_any_admin_entry(self) -> None:
        app = SimpleNamespace(allowed_networks=(ipaddress.ip_network("192.168.1.0/24"),))
        for path in (
            "/admin.html",
            "//admin.html",
            "/src/../admin.html",
            "/src/admin.js",
            "/assets/../src/admin.js",
            "/api/auth/admin/status",
        ):
            handler = Handler.__new__(Handler)
            handler.server = SimpleNamespace(app=app)
            handler.client_address = ("192.168.1.23", 54321)
            errors: list[tuple[str, int]] = []
            handler.send_error_json = lambda message, code=400: errors.append((message, code))  # type: ignore[method-assign]
            handler.authenticated_device = lambda touch=True: {"device_id": "paired"}  # type: ignore[method-assign]

            self.assertFalse(handler.authorize(path))
            self.assertEqual(errors[0][1], 403)

    def test_service_mode_uses_real_bound_address(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = self.make_app(Path(temp))
            with patch("backend.app.discover_lan_ipv4", return_value=("192.168.1.23", "en0")):
                local = app.service_status(SimpleNamespace(server_address=("127.0.0.1", 8765)))
                lan = app.service_status(SimpleNamespace(server_address=("0.0.0.0", 8765)))
            self.assertEqual(local["mode"], "local")
            self.assertEqual(lan["mode"], "lan")
            self.assertEqual(lan["lan_url"], "http://192.168.1.23:8765")
            app.db.close()

    def test_lan_restart_refuses_active_download_and_does_not_launch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = self.make_app(Path(temp))
            app.db.execute(
                "INSERT INTO tasks(id, kind, status, created_at, updated_at) VALUES ('active', 'download', 'waiting', 'now', 'now')"
            )
            app.db.commit()
            server = SimpleNamespace(server_address=("127.0.0.1", 8765))
            with patch("backend.app.discover_lan_ipv4", return_value=("192.168.1.23", "en0")), patch("backend.app.subprocess.Popen") as popen:
                with self.assertRaises(LanRestartConflict):
                    app.request_lan_restart(server)
            popen.assert_not_called()
            app.db.close()

    def test_lan_mode_is_idempotent_and_does_not_launch_second_process(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = self.make_app(Path(temp))
            server = SimpleNamespace(server_address=("0.0.0.0", 8765))
            with patch("backend.app.discover_lan_ipv4", return_value=("192.168.1.23", "en0")), patch("backend.app.subprocess.Popen") as popen:
                code, payload = app.request_lan_restart(server)
            self.assertEqual(code, 200)
            self.assertFalse(payload["restarting"])
            popen.assert_not_called()
            app.db.close()

    def test_safe_lan_restart_launches_helper_with_server_selected_pid_and_port(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            app = self.make_app(Path(temp))
            server = SimpleNamespace(server_address=("127.0.0.1", 8765))
            with (
                patch("backend.app.discover_lan_ipv4", return_value=("192.168.1.23", "en0")),
                patch("backend.app.subprocess.Popen") as popen,
                patch.object(App, "_shutdown_after_response", return_value=None),
            ):
                code, payload = app.request_lan_restart(server)
            self.assertEqual(code, 202)
            self.assertTrue(payload["restarting"])
            arguments, keywords = popen.call_args
            self.assertEqual(arguments[0][1].isdigit(), True)
            self.assertEqual(keywords["env"]["JM_WEBUI_LAN_IP"], "192.168.1.23")
            self.assertEqual(keywords["env"]["JM_WEBUI_PORT"], "8765")
            app.db.close()


if __name__ == "__main__":
    unittest.main()
