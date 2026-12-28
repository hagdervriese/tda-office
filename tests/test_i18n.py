"""Tests for EN/DE internationalization, key parity, German PDFs, and live GUI switching."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tda_office.core.config import load_config
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import (
    TRANSLATIONS,
    format_duration,
    get_language,
    label_payment,
    label_preorder_status,
    label_vehicle,
    set_language,
    t,
)
from tda_office.core.models import Employee, PreOrder
from tda_office.core.preorders_pdf import build_preorders_html
from tda_office.gui.main_window import AccountDialog, MainWindow
from tda_office.gui.templates_view import TemplateDialog


class I18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self) -> None:
        set_language("en")

    def test_catalog_key_parity(self) -> None:
        en_keys = set(TRANSLATIONS["en"].keys())
        de_keys = set(TRANSLATIONS["de"].keys())
        self.assertEqual(en_keys - de_keys, set(), "Missing German translation keys")
        self.assertEqual(de_keys - en_keys, set(), "Extra German translation keys")

    def test_german_labels_and_wire_value_preservation(self) -> None:
        set_language("de")
        self.assertEqual(get_language(), "de")
        self.assertEqual(label_payment("Cash"), "Bar")
        self.assertEqual(label_payment("FixedPrice"), "Festpreis")
        self.assertEqual(label_payment("Invoice"), "Rechnung")
        self.assertEqual(label_vehicle("TaxiBus"), "Großraumtaxi")
        self.assertEqual(label_vehicle("WheelchairTaxi"), "Rollstuhltaxi")
        self.assertEqual(label_preorder_status("OPEN"), "Offen")
        self.assertEqual(label_preorder_status("COMPLETED"), "Erledigt")

        self.assertEqual(format_duration(0), "0 Min.")
        self.assertEqual(format_duration(26 * 60_000), "26 Min.")
        self.assertEqual(format_duration(86 * 60_000), "1 Std. 26 Min.")
        self.assertEqual(format_duration(120 * 60_000), "2 Std.")

        set_language("en")
        self.assertEqual(format_duration(86 * 60_000), "1 h 26 min")
        self.assertEqual(format_duration(26 * 60_000), "26 min")
        self.assertEqual(format_duration(120 * 60_000), "2 h")
        set_language("de")

        # UI shows "Festpreis", built model MUST keep wire value "FixedPrice"!
        dlg = TemplateDialog(contacts=[])
        dlg.name_edit.setText("Flughafen")
        idx = dlg.payment_combo.findData("FixedPrice")
        self.assertGreaterEqual(idx, 0)
        self.assertEqual(dlg.payment_combo.itemText(idx), "Festpreis")
        dlg.payment_combo.setCurrentIndex(idx)
        built = dlg.build_template()
        self.assertEqual(built.type_payment, "FixedPrice")
        dlg.close()

    def test_german_preorder_pdf_html(self) -> None:
        set_language("de")
        d = date(2026, 12, 14)  # Monday -> Montag
        pickup_ms = int(datetime(2026, 12, 14, 6, 15).timestamp() * 1000)
        order = PreOrder(
            pickup_time=pickup_ms,
            passenger="Muster, Erika",
            type_vehicle="WheelchairTaxi",
            type_payment="Invoice",
            is_bulky=True,
        )
        html_out = build_preorders_html(orders=[order], start_date=d, end_date=d)
        self.assertIn("Vorbestellungen", html_out)
        self.assertIn("Montag, 14.12.2026", html_out)
        self.assertIn("Rechnung", html_out)
        self.assertIn("Rollstuhltaxi", html_out)
        self.assertIn("Sperrgepäck", html_out)

    def test_live_toolbar_language_switch_persists(self) -> None:
        set_language("en")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = TdaDatabase(db_path=root / "tda.db", backup_dir=root / "bkp")
            cfg_path = root / "config.json"
            emp = db.save_employee(Employee(driver_id="112", last_name="Mustermann"))
            driver = db.create_user("hans", "1234", role="DRIVER", employee_uuid=emp.uuid)

            win = MainWindow(
                current_user=driver,
                db=db,
                config_path=cfg_path,
                enable_live_monitor=False,
            )
            self.assertEqual(win.tabs.tabText(0), "My Shifts & Reports")
            self.assertEqual(win.tabs.tabText(1), "Efficiency")
            self.assertEqual(win.tabs.tabText(2), "Pre-Orders")
            self.assertEqual(win.tabs.tabText(3), "Contacts")

            # Switch to German via AccountDialog (opened from top-right user button)
            assert win.account_btn is not None
            dlg = AccountDialog(
                db=db,
                user=driver,
                display_name=win.account_btn.text(),
                current_lang_pref=win.config.language,
                parent=win,
            )
            dlg.language_changed.connect(win.apply_language)
            de_idx = dlg.lang_combo.findData("de")
            dlg.lang_combo.setCurrentIndex(de_idx)
            self.assertEqual(dlg.windowTitle(), "Konto & Einstellungen")
            dlg.close()

            self.assertEqual(win.tabs.tabText(0), t("main.tab.shifts_driver"))
            self.assertEqual(win.tabs.tabText(0), "Meine Schichten & Berichte")
            self.assertEqual(win.tabs.tabText(1), "Effizienz")
            self.assertEqual(win.tabs.tabText(2), "Vorbestellungen")
            self.assertEqual(win.tabs.tabText(3), "Kontakte")
            self.assertEqual(win.tabs.tabText(4), "Fahrtvorlagen")
            self.assertEqual(load_config(cfg_path).language, "de")
            win.close()


if __name__ == "__main__":
    unittest.main()
