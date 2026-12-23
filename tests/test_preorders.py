"""Automated tests for Pre-Order storage, timespan queries, PDF export, and GUI."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import set_language
from tda_office.core.models import Address, Employee, PreOrder, RideTemplate
from tda_office.core.preorders_pdf import build_preorders_html, export_preorders_pdf
from tda_office.gui.main_window import MainWindow
from tda_office.gui.preorders_view import PreOrderDialog, _date_to_range_ms


class PreOrdersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        set_language("en")
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = TdaDatabase(
            db_path=self.root / "tda_office.db",
            backup_dir=self.root / "backups",
        )
        self.emp1 = self.db.save_employee(Employee(driver_id="112", last_name="Mustermann", first_name="Max"))
        self.emp2 = self.db.save_employee(Employee(driver_id="115", last_name="Meyer", first_name="Anna"))
        self.driver1 = self.db.create_user("hans", "1234", role="DRIVER", employee_uuid=self.emp1.uuid)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_preorder_crud_timespan_and_employee_scoping(self) -> None:
        today = date.today()
        tmrw = today + timedelta(days=1)
        next_week = today + timedelta(days=10)

        t_tmrw_1 = int(datetime(tmrw.year, tmrw.month, tmrw.day, 6, 30).timestamp() * 1000)
        t_tmrw_2 = int(datetime(tmrw.year, tmrw.month, tmrw.day, 9, 15).timestamp() * 1000)
        t_far = int(datetime(next_week.year, next_week.month, next_week.day, 14, 0).timestamp() * 1000)

        o1 = self.db.save_pre_order(
            PreOrder(
                pickup_time=t_tmrw_1,
                passenger="Muster, Erika",
                payer="Krankenversicherung",
                start_address="Hauptstraße 12, Musterdorf",
                destination_address="Klinikum Musterstadt",
                type_payment="Invoice",
                employee_uuid=self.emp1.uuid,
                notes="Ring 2nd floor",
            )
        )
        o2 = self.db.save_pre_order(
            PreOrder(
                pickup_time=t_tmrw_2,
                passenger="Other Driver Customer",
                start_address="Hauptstr 1",
                destination_address="Bahnhof Musterstadt",
                employee_uuid=self.emp2.uuid,
            )
        )
        o3 = self.db.save_pre_order(
            PreOrder(
                pickup_time=t_far,
                passenger="Pool Customer",
                start_address="Markt 3",
                destination_address="Flughafen Bremen",
                employee_uuid=None,
            )
        )

        # Tomorrow only, scoped to emp1 (+ unassigned pool): should see o1 only
        s_ms, e_ms = _date_to_range_ms(tmrw, tmrw)
        emp1_tmrw = self.db.list_pre_orders(
            start_ms=s_ms, end_ms=e_ms, employee_uuid=self.emp1.uuid, include_unassigned=True
        )
        self.assertEqual([o.uuid for o in emp1_tmrw], [o1.uuid])

        # Tomorrow only, Admin (all drivers): sees o1 and o2 in chronological order
        all_tmrw = self.db.list_pre_orders(start_ms=s_ms, end_ms=e_ms)
        self.assertEqual([o.uuid for o in all_tmrw], [o1.uuid, o2.uuid])

        # Soft delete hides o1
        self.assertTrue(self.db.soft_delete_pre_order(o1.uuid))
        self.assertEqual(len(self.db.list_pre_orders(start_ms=s_ms, end_ms=e_ms)), 1)

        # Far date returns unassigned pool order o3
        s_far, e_far = _date_to_range_ms(next_week, next_week)
        far_items = self.db.list_pre_orders(
            start_ms=s_far, end_ms=e_far, employee_uuid=self.emp1.uuid, include_unassigned=True
        )
        self.assertEqual([o.uuid for o in far_items], [o3.uuid])

    def test_preorder_html_and_real_pdf_generation(self) -> None:
        tmrw = date.today() + timedelta(days=1)
        pickup_ms = int(datetime(tmrw.year, tmrw.month, tmrw.day, 7, 45).timestamp() * 1000)
        order = PreOrder(
            pickup_time=pickup_ms,
            passenger="Muster, Erika",
            phone="+49 170 555000",
            payer="Krankenversicherung",
            start_address="Hauptstraße 12, 12345 Musterdorf",
            destination_address="Klinikum Musterstadt",
            type_vehicle="WheelchairTaxi",
            type_payment="Invoice",
            is_bulky=True,
            employee_uuid=self.emp1.uuid,
            notes="Wheelchair ramp needed",
        )

        html_out = build_preorders_html(
            orders=[order],
            start_date=tmrw,
            end_date=tmrw,
            employees_by_uuid={self.emp1.uuid: self.emp1},
            company_name="Taxi & Mietwagen Muster",
            scope_label=self.emp1.display_name,
        )
        self.assertIn("Muster, Erika", html_out)
        self.assertIn("07:45", html_out)
        self.assertIn("Wheelchair Taxi", html_out)
        self.assertIn("Wheelchair ramp needed", html_out)

        pdf_path = self.root / "out" / "preorders_test.pdf"
        written = export_preorders_pdf(
            output_path=pdf_path,
            orders=[order],
            start_date=tmrw,
            end_date=tmrw,
            employees_by_uuid={self.emp1.uuid: self.emp1},
            company_name="Taxi & Mietwagen Muster",
            scope_label=self.emp1.display_name,
        )
        self.assertTrue(written.is_file())
        raw = written.read_bytes()
        self.assertTrue(raw.startswith(b"%PDF-"), "Output must be a valid PDF document")
        self.assertGreater(len(raw), 2000)

    def test_preorder_dialog_template_fill_and_view(self) -> None:
        tpl = self.db.save_ride_template(
            RideTemplate(
                template_name="Muster → Klinikum",
                payer="Krankenversicherung",
                passenger="Muster, Erika",
                start_address="Hauptstraße 12, Musterdorf",
                destination_address="Klinikum Musterstadt",
                type_payment="Invoice",
            )
        )
        contact = self.db.save_address(
            Address(first_name="Erika", last_name="Muster", street="Hauptstraße", house_number="12", city="Musterdorf")
        )
        dlg = PreOrderDialog(
            contacts=[contact],
            templates=[tpl],
            employees=[self.emp1],
            default_employee_uuid=self.emp1.uuid,
        )
        # New pre-order starts with empty date & time and warns if saved unset
        from unittest.mock import patch
        from PySide6.QtCore import QDate

        self.assertFalse(dlg.date_edit.has_date())
        self.assertFalse(dlg.time_picker.has_time())
        assert dlg.tpl_combo is not None
        dlg.tpl_combo.setCurrentIndex(1)
        dlg._apply_selected_template()

        with patch("tda_office.gui.preorders_view.QMessageBox.warning") as warn_mock:
            dlg._on_accept()
            self.assertEqual(warn_mock.call_count, 1)

        # Setting only date still warns about missing time
        dlg.date_edit.setDate(QDate.currentDate().addDays(1))
        self.assertTrue(dlg.date_edit.has_date())
        with patch("tda_office.gui.preorders_view.QMessageBox.warning") as warn_mock:
            dlg._on_accept()
            self.assertEqual(warn_mock.call_count, 1)

        # Setting time lets save succeed
        dlg.time_picker.hour_spin.setValue(6)
        dlg.time_picker.minute_spin.setValue(15)
        self.assertTrue(dlg.time_picker.has_time())
        built = dlg.build_pre_order()
        built_dt = datetime.fromtimestamp(built.pickup_time / 1000.0)
        self.assertEqual((built_dt.hour, built_dt.minute), (6, 15))
        self.assertEqual(built.passenger, "Muster, Erika")
        self.assertEqual(built.destination_address, "Klinikum Musterstadt")
        self.assertEqual(built.type_payment, "Invoice")
        self.assertEqual(built.employee_uuid, self.emp1.uuid)
        dlg.close()

        # Editing an existing pre-order DOES prefill its saved date & time
        edit_dlg = PreOrderDialog(
            contacts=[contact],
            templates=[tpl],
            employees=[self.emp1],
            order=built,
        )
        self.assertTrue(edit_dlg.date_edit.has_date())
        self.assertTrue(edit_dlg.time_picker.has_time())
        self.assertEqual((edit_dlg.time_picker.time().hour(), edit_dlg.time_picker.time().minute()), (6, 15))
        edit_dlg.close()

        self.db.save_pre_order(built)

        win = MainWindow(
            current_user=self.driver1,
            db=self.db,
            config_path=self.root / "config.json",
            enable_live_monitor=False,
        )
        # Default range is Today..+7 days, and new PreOrder defaults to tomorrow 08:00 -> visible!
        self.assertEqual(win.preorders_view.table.rowCount(), 1)
        win.close()


if __name__ == "__main__":
    unittest.main()
