from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.database import Database
from backend.services.auth import AuthService


class AuthServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.database = Database(root / "library.db")
        self.auth_dir = root / "auth"
        self.auth = AuthService(self.database, self.auth_dir)

    def tearDown(self) -> None:
        self.database.close()
        self.temporary.cleanup()

    def set_pin(self, pin: str) -> None:
        self.auth.pin_path.write_text(json.dumps({"pin": pin}), encoding="utf-8")
        self.auth.pin_path.chmod(0o600)

    def test_pin_persists_until_one_success_and_keeps_leading_zero(self) -> None:
        self.set_pin("0123")
        restarted = AuthService(self.database, self.auth_dir)
        self.assertEqual(restarted.current_pin(), "0123")

        paired = restarted.pair("192.168.1.20", "0123", "iPad Pro")
        self.assertIsNone(restarted.current_pin())
        self.assertIsNone(AuthService(self.database, self.auth_dir).current_pin())
        self.assertIsNotNone(restarted.authenticate(paired["token"], touch=False))
        row = self.database.execute("SELECT token_hash FROM paired_devices").fetchone()
        self.assertNotEqual(row["token_hash"], paired["token"])
        with self.assertRaises(LookupError):
            restarted.pair("192.168.1.21", "0123", "第二台设备")

    def test_five_failures_trigger_cooldown_without_consuming_pin(self) -> None:
        self.set_pin("4321")
        for _ in range(5):
            with self.assertRaises(ValueError):
                self.auth.pair("192.168.1.30", "0000", "iPhone")
        with self.assertRaises(PermissionError):
            self.auth.pair("192.168.1.30", "4321", "iPhone")
        self.assertEqual(self.auth.current_pin(), "4321")

    def test_revoked_token_stops_authenticating(self) -> None:
        self.set_pin("9876")
        paired = self.auth.pair("192.168.1.31", "9876", "iPad")
        self.assertTrue(self.auth.revoke(paired["device_id"]))
        self.assertIsNone(self.auth.authenticate(paired["token"], touch=False))

    def test_loopback_csrf_is_stable_without_device_cookie(self) -> None:
        token = self.auth.local_csrf()
        self.assertEqual(len(token), 64)
        self.assertEqual(AuthService(self.database, self.auth_dir).local_csrf(), token)


if __name__ == "__main__":
    unittest.main()
