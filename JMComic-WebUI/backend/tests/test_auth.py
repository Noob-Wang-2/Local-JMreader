from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.database import Database
from backend.services.auth import AuthService, DeviceCapacityError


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
        row = self.database.execute("SELECT token_hash, pairing_code FROM paired_devices").fetchone()
        self.assertNotEqual(row["token_hash"], paired["token"])
        self.assertEqual(row["pairing_code"], "0123")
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

    def test_default_capacity_is_two_and_accepts_only_integer_range(self) -> None:
        self.assertEqual(self.auth.max_devices(), 2)
        for value in (1, 2, 20):
            self.assertEqual(self.auth.set_max_devices(value), value)
            self.assertEqual(self.auth.max_devices(), value)
        for value in (0, 21, True, 2.0, "3"):
            with self.assertRaises(ValueError):
                self.auth.set_max_devices(value)  # type: ignore[arg-type]

        self.database.execute("UPDATE meta SET value='invalid' WHERE key='max_paired_devices'")
        self.database.commit()
        self.assertEqual(self.auth.max_devices(), 2)

    def test_capacity_blocks_pin_and_pair_until_limit_is_raised(self) -> None:
        self.set_pin("1111")
        first = self.auth.pair("192.168.1.10", "1111", "iPad")
        self.auth.regenerate_pin()
        second_pin = self.auth.current_pin()
        second = self.auth.pair("192.168.1.11", second_pin or "", "iPhone")

        self.assertEqual(self.auth.active_device_count(), 2)
        self.assertFalse(self.auth.capacity_available())
        with self.assertRaises(DeviceCapacityError):
            self.auth.regenerate_pin()
        with self.assertRaises(DeviceCapacityError):
            self.auth.pair("192.168.1.12", "9999", "第三台")

        self.assertEqual(self.auth.set_max_devices(3), 3)
        third_pin = self.auth.regenerate_pin()
        third = self.auth.pair("192.168.1.12", third_pin, "第三台")
        self.assertIsNotNone(self.auth.authenticate(third["token"], touch=False))
        self.assertTrue(self.auth.revoke(first["device_id"]))
        self.assertEqual(self.auth.active_device_count(), 2)
        self.assertIsNotNone(self.auth.authenticate(second["token"], touch=False))

    def test_limit_cannot_drop_below_active_devices_and_revoked_devices_do_not_count(self) -> None:
        self.set_pin("2222")
        first = self.auth.pair("192.168.1.20", "2222", "iPad")
        self.auth.regenerate_pin()
        second_pin = self.auth.current_pin()
        self.auth.pair("192.168.1.21", second_pin or "", "iPhone")

        with self.assertRaises(DeviceCapacityError):
            self.auth.set_max_devices(1)
        self.assertTrue(self.auth.revoke(first["device_id"]))
        self.assertEqual(self.auth.set_max_devices(1), 1)
        self.assertEqual(self.auth.active_device_count(), 1)

    def test_legacy_device_without_pairing_code_is_listed_as_null(self) -> None:
        self.database.execute(
            "INSERT INTO paired_devices(device_id, device_name, token_hash, pairing_code, created_at, last_seen_at) "
            "VALUES ('legacy', '旧 iPad', 'legacy-hash', NULL, 'old', 'old')"
        )
        self.database.commit()
        device = self.auth.list_devices()[0]
        self.assertEqual(device["device_id"], "legacy")
        self.assertIsNone(device["pairing_code"])


if __name__ == "__main__":
    unittest.main()
