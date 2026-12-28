"""Headless Qt 6 GUI smoke tests (Admin mode, Driver mode, dialogs, live indicator)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tda_office.core.config import load_config
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import set_language
from tda_office.core.models import Address, Employee, PairedDevice, RideTemplate
from tda_office.gui.admin_view import CreateDriverUserDialog, DeviceDialog, EmployeeDialog
from tda_office.gui.contacts_view import ContactDialog
from tda_office.gui.login_dialog import AdminSetupDialog, LoginDialog
from tda_office.gui.main_window import AccountDialog, ChangePasswordDialog, MainWindow
from tda_office.gui.templates_view import TemplateDialog


class GuiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        set_language("en")
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = TdaDatabase(
            db_path=root / "tda_office.db",
            backup_dir=root / "backups",
        )
        self.cfg_path = root / "config.json"

        self.admin = self.db.create_user("admin", "admin123", role="ADMIN")
        self.emp = self.db.save_employee(
            Employee(driver_id="112", first_name="Max", last_name="Mustermann")
        )
        self.driver = self.db.create_user(
            "hans", "driver123", role="DRIVER", employee_uuid=self.emp.uuid
        )
        self.device = self.db.save_device(
            PairedDevice(
                device_id="dev-uuid-112",
                device_name="Driver Phone",
                last_host="192.168.1.42",
                port=8080,
                sync_token="tok-112",
                employee_uuid=self.emp.uuid,
                is_allowed=True,
            )
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_admin_mode_window(self) -> None:
        win = MainWindow(
            current_user=self.admin,
            db=self.db,
            config_path=self.cfg_path,
            enable_live_monitor=False,
        )
        self.assertIsNotNone(win.admin_view)
        self.assertIsNone(win.connection_badge)
        self.assertIsNotNone(win.account_btn)
        assert win.account_btn is not None
        self.assertIn("admin", win.account_btn.text())
        assert win.admin_view is not None
        self.assertEqual(win.admin_view.subtabs.count(), 4)
        self.assertEqual(win.admin_view.emp_table.rowCount(), 1)
        self.assertEqual(win.admin_view.user_table.rowCount(), 2)
        self.assertEqual(win.admin_view.dev_table.rowCount(), 1)

        # Office Settings live inside Administration -> Office Settings & Backup
        pdf_out_dir = Path(self.tmp.name) / "pdfs"
        pdf_out_dir.mkdir()
        win.admin_view.timeout_spin.setValue(25)
        win.admin_view.max_backups_spin.setValue(15)
        win.admin_view.pdf_viewer_edit.setText("flatpak run org.kde.okular")
        win.admin_view.pdf_dir_edit.setText(str(pdf_out_dir))
        win.admin_view._save_office_settings()
        saved_cfg = load_config(self.cfg_path)
        self.assertEqual(saved_cfg.timeout_seconds, 25)
        self.assertEqual(saved_cfg.max_backups, 15)
        self.assertEqual(saved_cfg.pdf_viewer, "flatpak run org.kde.okular")
        self.assertEqual(saved_cfg.pdf_output_dir, str(pdf_out_dir))
        self.assertEqual(win.config.timeout_seconds, 25)
        self.assertEqual(win.config.pdf_viewer, "flatpak run org.kde.okular")
        self.assertEqual(win.config.pdf_output_dir, str(pdf_out_dir))
        win.close()

        # Verify PDF viewer command resolution, PDF output dir & AppImage environment sanitization
        from tda_office.core.config import (
            build_clean_subprocess_env,
            resolve_pdf_output_dir,
            resolve_pdf_viewer_command,
        )

        self.assertEqual(resolve_pdf_output_dir(str(pdf_out_dir)), pdf_out_dir)

        pdf_p = Path("/tmp/report.pdf")
        self.assertEqual(
            resolve_pdf_viewer_command(pdf_p, "flatpak run org.kde.okular"),
            ["flatpak", "run", "org.kde.okular", "/tmp/report.pdf"],
        )
        self.assertEqual(
            resolve_pdf_viewer_command(pdf_p, "okular"),
            ["okular", "/tmp/report.pdf"],
        )
        cleaned = build_clean_subprocess_env(
            {
                "APPDIR": "/tmp/.mount_tda123",
                "LD_LIBRARY_PATH": "/tmp/.mount_tda123/usr/lib:/usr/local/lib",
                "QT_PLUGIN_PATH": "/tmp/.mount_tda123/usr/lib/plugins",
                "PATH": "/usr/bin",
            }
        )
        self.assertEqual(cleaned.get("LD_LIBRARY_PATH"), "/usr/local/lib")
        self.assertNotIn("QT_PLUGIN_PATH", cleaned)

    def test_driver_mode_window_shared_directory_and_indicator(self) -> None:
        self.db.save_address(
            Address(
                first_name="Erika",
                last_name="Muster",
                street="Hauptstraße",
                house_number="12",
                postal_code="12345",
                city="Musterdorf",
            )
        )
        self.db.save_ride_template(
            RideTemplate(
                template_name="Muster → Klinikum",
                payer="Krankenversicherung",
                passenger="Muster",
                start_address="Hauptstraße 12, 12345 Musterdorf",
                destination_address="Klinikum Musterstadt",
                type_payment="Invoice",
            )
        )

        win = MainWindow(
            current_user=self.driver,
            db=self.db,
            config_path=self.cfg_path,
            enable_live_monitor=False,
        )
        self.assertIsNone(win.admin_view)
        self.assertIsNotNone(win.connection_badge)
        self.assertIsNotNone(win.account_btn)
        assert win.account_btn is not None
        self.assertEqual(win.account_btn.text(), "Max Mustermann")
        assert win.connection_badge is not None
        self.assertIn("Driver Phone", win.connection_badge.text_label.text())

        self.assertEqual(win.contacts_view.table.rowCount(), 1)
        self.assertEqual(win.templates_view.table.rowCount(), 1)

        win.contacts_view.search_edit.setText("NoMatch")
        self.assertEqual(win.contacts_view.table.rowCount(), 0)
        win.contacts_view.search_edit.setText("Musterdorf")
        self.assertEqual(win.contacts_view.table.rowCount(), 1)
        win.close()

    def test_dialogs_construct_cleanly(self) -> None:
        contacts = [
            Address(first_name="Max", last_name="Muster", street="Hauptstr.", house_number="1", city="Musterstadt")
        ]
        c_dlg = ContactDialog()
        c_dlg.last_name_edit.setText("Meyer")
        self.assertEqual(c_dlg.build_address().last_name, "Meyer")
        c_dlg.close()

        t_dlg = TemplateDialog(contacts=contacts)
        t_dlg.name_edit.setText("Airport Run")
        t_dlg.payment_combo.setCurrentIndex(t_dlg.payment_combo.findData("FixedPrice"))
        built = t_dlg.build_template()
        self.assertEqual(built.template_name, "Airport Run")
        self.assertEqual(built.type_payment, "FixedPrice")
        t_dlg.close()

        e_dlg = EmployeeDialog()
        e_dlg.driver_id_edit.setText("115")
        e_dlg.last_name_edit.setText("Meier")
        self.assertEqual(e_dlg.build_employee().driver_id, "115")
        e_dlg.close()

        u_dlg = CreateDriverUserDialog([self.emp])
        u_dlg.username_edit.setText("driver2")
        u_dlg.password_edit.setText("1234")
        u_dlg.confirm_edit.setText("1234")
        self.assertEqual(u_dlg.values()[0], "driver2")
        u_dlg.close()

        d_dlg = DeviceDialog([self.emp], device=self.device)
        self.assertEqual(d_dlg.build_device().device_id, "dev-uuid-112")
        d_dlg.close()

        l_dlg = LoginDialog(self.db, config_path=self.cfg_path)
        self.assertEqual(l_dlg.user_combo.count(), 2)
        # Log in as driver 'hans' -> remembers last_username in config.json
        l_dlg.user_combo.setCurrentIndex(l_dlg.user_combo.findData("hans"))
        l_dlg.password_edit.setText("driver123")
        l_dlg._on_login()
        self.assertIsNotNone(l_dlg.authenticated_user)
        self.assertEqual(load_config(self.cfg_path).last_username, "hans")
        l_dlg.close()

        # Reopening LoginDialog automatically preselects 'hans'
        l_dlg2 = LoginDialog(self.db, config_path=self.cfg_path)
        self.assertEqual(l_dlg2.user_combo.currentData(), "hans")
        # Switching to 'admin' updates last_username
        l_dlg2.user_combo.setCurrentIndex(l_dlg2.user_combo.findData("admin"))
        l_dlg2.password_edit.setText("admin123")
        l_dlg2._on_login()
        self.assertEqual(load_config(self.cfg_path).last_username, "admin")
        l_dlg2.close()

        # Reopening now preselects 'admin'
        l_dlg3 = LoginDialog(self.db, config_path=self.cfg_path)
        self.assertEqual(l_dlg3.user_combo.currentData(), "admin")
        l_dlg3.close()

        s_dlg = AdminSetupDialog(self.db)
        s_dlg.close()

        # AccountDialog & ChangePasswordDialog
        a_dlg = AccountDialog(
            db=self.db,
            user=self.driver,
            display_name="Max Mustermann",
            current_lang_pref="en",
        )
        self.assertFalse(a_dlg.logout_requested)
        a_dlg._on_logout()
        self.assertTrue(a_dlg.logout_requested)
        a_dlg.close()

        from unittest.mock import patch

        pw_dlg = ChangePasswordDialog(self.db, self.driver)
        # Wrong current password must not change password
        pw_dlg.current_pw_edit.setText("wrong")
        pw_dlg.new_pw_edit.setText("newpass99")
        pw_dlg.confirm_pw_edit.setText("newpass99")
        with patch("tda_office.gui.main_window.QMessageBox.warning") as warn_mock:
            pw_dlg._on_accept()
            self.assertEqual(warn_mock.call_count, 1)
        self.assertIsNotNone(self.db.authenticate_user("hans", "driver123"))

        # Correct current password updates password
        pw_dlg.current_pw_edit.setText("driver123")
        with patch("tda_office.gui.main_window.QMessageBox.information") as info_mock:
            pw_dlg._on_accept()
            self.assertEqual(info_mock.call_count, 1)
        self.assertIsNone(self.db.authenticate_user("hans", "driver123"))
        self.assertIsNotNone(self.db.authenticate_user("hans", "newpass99"))
        pw_dlg.close()

    def test_smart_address_picker_and_autocomplete(self) -> None:
        from PySide6.QtWidgets import QLineEdit
        from tda_office.gui.address_picker import (
            ContactPickerDialog,
            attach_address_completer,
            filter_contacts,
        )

        contacts = [
            Address(
                first_name="Krankenhaus",
                last_name="Borromäus",
                street="Kirchstrasse",
                house_number="62-67",
                postal_code="12346",
                city="Musterstadt",
            ),
            Address(
                first_name="Praxis",
                last_name="Dr Müller",
                street="Annenstr",
                house_number="11",
                postal_code="12346",
                city="Musterstadt",
            ),
            Address(
                first_name="Marga",
                last_name="Müller",
                street="Holtgaster Str",
                house_number="3",
                postal_code="12347",
                city="Musterdorf",
            ),
        ]

        # Multi-word order-independent & German umlaut/ß matching
        self.assertEqual(len(filter_contacts(contacts, "Borromäus Krankenhaus")), 1)
        self.assertEqual(len(filter_contacts(contacts, "borromaus kirchstraße")), 1)
        self.assertEqual(len(filter_contacts(contacts, "Müller")), 2)
        self.assertEqual(len(filter_contacts(contacts, "Mueller")), 2)
        self.assertEqual(len(filter_contacts(contacts, "Muller Praxis")), 1)

        # Inline autocomplete matches by name and inserts clean formatted_address
        edit = QLineEdit()
        ctrl = attach_address_completer(edit, contacts)
        assert ctrl is not None
        ctrl._on_text_edited("Borromäus Krankenhaus")
        self.assertEqual(ctrl.proxy.rowCount(), 1)
        ctrl._apply_contact(contacts[0])
        self.assertEqual(edit.text(), "Kirchstrasse 62-67, 12346 Musterstadt")

        # Searchable ContactPickerDialog
        dlg = ContactPickerDialog(contacts, initial_query="müller")
        self.assertEqual(dlg.table.rowCount(), 2)
        dlg._accept_selected()
        self.assertIsNotNone(dlg.selected_contact)
        assert dlg.selected_contact is not None
        self.assertIn("Müller", dlg.selected_contact.last_name)
        dlg.close()

    def test_pixel_style_clock_time_picker(self) -> None:
        from PySide6.QtCore import QPointF, QTime
        from tda_office.gui.time_picker import ClockTimePickerDialog

        dlg = ClockTimePickerDialog(QTime(8, 30))
        face = dlg.clock_face
        cx, cy = face.width() / 2.0, face.height() / 2.0

        # Starts in hour mode
        self.assertEqual(face.mode, "hour")
        self.assertEqual(dlg.hour_btn.text(), "08")
        self.assertEqual(dlg.minute_btn.text(), "30")

        # Outer ring = first 12 hours (00..11)
        self.assertEqual(face.value_at_pos(QPointF(cx, cy - 102)), 0)   # 12 o'clock -> 00
        self.assertEqual(face.value_at_pos(QPointF(cx + 102, cy)), 3)   # 3 o'clock -> 03
        self.assertEqual(face.value_at_pos(QPointF(cx, cy + 102)), 6)   # 6 o'clock -> 06
        self.assertEqual(face.value_at_pos(QPointF(cx - 102, cy)), 9)   # 9 o'clock -> 09

        # Inner ring = second 12 hours (12..23)
        self.assertEqual(face.value_at_pos(QPointF(cx, cy - 64)), 12)   # 12 o'clock -> 12
        self.assertEqual(face.value_at_pos(QPointF(cx + 64, cy)), 15)   # 3 o'clock -> 15
        self.assertEqual(face.value_at_pos(QPointF(cx, cy + 64)), 18)   # 6 o'clock -> 18
        self.assertEqual(face.value_at_pos(QPointF(cx - 64, cy)), 21)   # 9 o'clock -> 21

        # Committing hour auto-advances to minute mode
        face.hour_committed.emit(15)
        self.assertEqual(face.mode, "minute")
        self.assertEqual(dlg.hour_btn.text(), "15")

        # Minute ring = 5-minute steps (00..55)
        self.assertEqual(face.value_at_pos(QPointF(cx, cy - 102)), 0)
        self.assertEqual(face.value_at_pos(QPointF(cx + 102, cy)), 15)
        self.assertEqual(face.value_at_pos(QPointF(cx, cy + 102)), 30)
        self.assertEqual(face.value_at_pos(QPointF(cx - 102, cy)), 45)
        face.minute_changed.emit(45)
        self.assertEqual(dlg.selected_time(), QTime(15, 45))

        # Clicking header tiles switches modes freely
        dlg.hour_btn.click()
        self.assertEqual(face.mode, "hour")
        dlg.minute_btn.click()
        self.assertEqual(face.mode, "minute")
        dlg.close()


if __name__ == "__main__":
    unittest.main()
