"""Unit tests for XDG config and SQLite database storage."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path

from tda_office.core.auth import hash_password, verify_password
from tda_office.core.config import AppConfig, load_config, save_config
from tda_office.core.database import TdaDatabase
from tda_office.core.models import (
    Address,
    Employee,
    PairedDevice,
    ProfileInfo,
    RideTemplate,
)


class DatabaseAndConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = TdaDatabase(
            db_path=root / "data" / "tda_office.db",
            backup_dir=root / "data" / "backups",
        )
        self.cfg_path = root / "config" / "config.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_config_roundtrip_and_permissions(self) -> None:
        cfg = AppConfig(
            host="192.168.1.42",
            port=8080,
            sync_token="secret-token-123",
            timeout_seconds=12,
            backup_before_sync=True,
        )
        saved = save_config(cfg, self.cfg_path)
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)

        loaded = load_config(self.cfg_path)
        self.assertEqual(loaded.host, "192.168.1.42")
        self.assertEqual(loaded.port, 8080)
        self.assertEqual(loaded.sync_token, "secret-token-123")
        self.assertEqual(loaded.base_url, "http://192.168.1.42:8080")
        self.assertTrue(loaded.is_configured())

    def test_address_crud_search_and_soft_delete(self) -> None:
        addr = Address(
            first_name="Erika",
            last_name="Muster",
            postal_code="12345",
            city="Musterdorf",
            street="Hauptstrasse",
            house_number="12",
        )
        self.db.save_address(addr)

        listed = self.db.list_addresses()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].display_name, "Muster, Erika")
        self.assertEqual(listed[0].formatted_address, "Hauptstrasse 12, 12345 Musterdorf")

        self.assertEqual(len(self.db.list_addresses(search="Musterdorf")), 1)
        self.assertEqual(len(self.db.list_addresses(search="Nonexistent")), 0)

        self.assertTrue(self.db.soft_delete_address(addr.uuid))
        self.assertEqual(len(self.db.list_addresses(include_deleted=False)), 0)
        deleted = self.db.list_addresses(include_deleted=True)
        self.assertEqual(len(deleted), 1)
        self.assertIsNotNone(deleted[0].deleted_at)

    def test_ride_template_crud_and_soft_delete(self) -> None:
        tpl = RideTemplate(
            template_name="Muster → Klinikum",
            payer="Krankenversicherung",
            passenger="Muster",
            start_address="Hauptstrasse 12, Musterdorf",
            destination_address="Klinikum Musterstadt",
            type_payment="Invoice",
        )
        self.db.save_ride_template(tpl)

        items = self.db.list_ride_templates(search="Klinikum")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].type_payment, "Invoice")

        self.assertTrue(self.db.soft_delete_ride_template(tpl.uuid))
        self.assertEqual(len(self.db.list_ride_templates()), 0)
        self.assertEqual(len(self.db.get_ride_templates_modified_since(0)), 1)

    def test_profile_and_backup_rotation(self) -> None:
        prof = ProfileInfo(
            company_name="Taxi Muster",
            driver_name="Mustermann, Max",
            driver_id="112",
            vehicle_number="WG12",
            currency="EUR",
            pricing_plan={"global": {"addonPrice": 5.0}},
        )
        self.db.save_profile(prof)
        loaded = self.db.get_profile()
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.driver_id, "112")
        self.assertEqual(loaded.pricing_plan["global"]["addonPrice"], 5.0)

        for _ in range(4):
            self.db.create_backup(max_backups=2)
        backups = list(self.db.backup_dir.glob("tda_office_*.db"))
        self.assertEqual(len(backups), 2)

    def test_auth_employees_users_and_devices(self) -> None:
        h = hash_password("s3cr3t!")
        self.assertTrue(verify_password("s3cr3t!", h))
        self.assertFalse(verify_password("wrong", h))

        self.assertFalse(self.db.has_admin())
        admin = self.db.create_user("admin", "adminpass", role="ADMIN")
        self.assertTrue(admin.is_admin)
        self.assertIsNone(admin.employee_uuid)
        self.assertTrue(self.db.has_admin())

        # Admin cannot be deleted
        self.assertFalse(self.db.delete_user(admin.uuid))

        # DRIVER requires an Employee
        with self.assertRaises(ValueError):
            self.db.create_user("orphan", "pass1234", role="DRIVER", employee_uuid=None)

        emp = self.db.save_employee(
            Employee(driver_id="112", first_name="Max", last_name="Mustermann", phone="0170-123")
        )
        driver = self.db.create_user("hans", "driver123", role="DRIVER", employee_uuid=emp.uuid)
        self.assertIsNotNone(self.db.authenticate_user("HANS", "driver123"))
        self.assertIsNone(self.db.authenticate_user("hans", "badpass"))

        # Disable blocks login
        self.db.set_user_active(driver.uuid, False)
        self.assertIsNone(self.db.authenticate_user("hans", "driver123"))
        self.db.set_user_active(driver.uuid, True)

        # Pair device & assign to Employee, then upgrade legacy device_id
        dev = self.db.save_device(
            PairedDevice(
                device_id="legacy:192.168.1.42:8080",
                device_name="Driver Phone",
                last_host="192.168.1.42",
                port=8080,
                sync_token="tok-123",
                employee_uuid=emp.uuid,
            )
        )
        assigned = self.db.get_device_for_employee(emp.uuid)
        self.assertIsNotNone(assigned)
        assert assigned is not None
        self.assertEqual(assigned.uuid, dev.uuid)

        self.db.update_device_endpoint(
            dev.uuid,
            host="192.168.1.43",
            port=8080,
            real_device_id="aaaa1111-2222-4333-8444-555555555555",
        )
        upgraded = self.db.get_device(dev.uuid)
        assert upgraded is not None
        self.assertEqual(upgraded.device_id, "aaaa1111-2222-4333-8444-555555555555")
        self.assertEqual(upgraded.last_host, "192.168.1.43")


if __name__ == "__main__":
    unittest.main()
