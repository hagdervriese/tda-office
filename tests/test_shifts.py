"""Automated tests for Milestone 2A: Shift sync, counter sanity checks, isolation, and ShiftsView."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import set_language
from tda_office.core.models import (
    Employee,
    PairedDevice,
    RideData,
    Shift,
    ShiftEvent,
    WaitStop,
    now_ms,
)
from tda_office.core.shift_calc import calculate_shift_summary
from tda_office.core.shift_report_pdf import (
    build_report_entries,
    export_shift_report_pdf,
    paginate_shift_entries,
)
from tda_office.core.sync_client import TdaSyncClient
from tda_office.gui.main_window import MainWindow
from tda_office.gui.shifts_view import (
    EditShiftDialog,
    ShiftEventDialog,
    SplitShiftDialog,
    WaitStopDialog,
    suggest_split_index,
)


def _sample_shift(shift_uuid: str = "sh-uuid-1", updated_at: int = 1000) -> Shift:
    t0 = int(datetime(2026, 12, 14, 5, 45).timestamp() * 1000)
    t_end = int(datetime(2026, 12, 14, 14, 45).timestamp() * 1000)  # 9.00 h
    return Shift(
        uuid=shift_uuid,
        start_time=t0,
        end_time=t_end,
        company_name="Taxi Muster",
        driver_name="Mustermann, Max",
        driver_id="112",
        vehicle_number="WG12, LER-MO 255",
        vehicle_counter_start=123456.0,
        vehicle_counter_end=123789.0,  # 333 km
        clock_counter_start=54000.0,
        clock_counter_end=54300.0,
        clock_counter_used_start=31000.0,
        clock_counter_used_end=31180.0,
        rides_counter_start=100,
        rides_counter_end=102,  # 2 rides
        price_counter_start=1000.0,
        price_counter_end=1090.55,  # 90.55 EUR
        updated_at=updated_at,
        events=[
            ShiftEvent(
                uuid=f"{shift_uuid}-ev1",
                shift_uuid=shift_uuid,
                type="TAXI",
                start_time=t0 + 30 * 60_000,
                end_time=t0 + 60 * 60_000,
                distance_meters=14000.0,
                ride_data=RideData(
                    payer="Krankenversicherung",
                    passenger="Muster",
                    start="Hauptstraße 12",
                    destination="Klinikum Musterstadt",
                    wait_time_seconds=600,
                    type_vehicle="Taxi",
                    type_payment="Invoice",
                    clock_price=55.55,
                    paid_price=55.55,  # intentionally non-zero -> must normalize to 0.0!
                    deposit=10.00,
                ),
                updated_at=updated_at,
            ),
            ShiftEvent(
                uuid=f"{shift_uuid}-ev2",
                shift_uuid=shift_uuid,
                type="TAXI",
                start_time=t0 + 90 * 60_000,
                end_time=t0 + 110 * 60_000,
                distance_meters=8500.0,
                ride_data=RideData(
                    passenger="Laufkunde",
                    start="Weenerstr",
                    destination="Musterdorf",
                    type_payment="Cash",
                    clock_price=35.00,
                    paid_price=35.00,
                ),
                updated_at=updated_at,
            ),
            ShiftEvent(
                uuid=f"{shift_uuid}-ev3",
                shift_uuid=shift_uuid,
                type="BREAK",
                start_time=t0 + 150 * 60_000,
                end_time=t0 + 225 * 60_000,  # 1.25 h
                updated_at=updated_at,
            ),
            ShiftEvent(
                uuid=f"{shift_uuid}-ev4",
                shift_uuid=shift_uuid,
                type="READINESS",
                start_time=t0 + 240 * 60_000,
                end_time=t0 + 375 * 60_000,  # 2.25 h
                updated_at=updated_at,
            ),
        ],
    )


class ShiftsTests(unittest.TestCase):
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
        self.admin = self.db.create_user("admin", "admin123", role="ADMIN")
        self.emp1 = self.db.save_employee(Employee(driver_id="112", last_name="Mustermann", first_name="Max"))
        self.emp2 = self.db.save_employee(Employee(driver_id="115", last_name="Meyer", first_name="Anna"))
        self.driver1 = self.db.create_user("hans", "1234", role="DRIVER", employee_uuid=self.emp1.uuid)
        self.driver2 = self.db.create_user("anna", "1234", role="DRIVER", employee_uuid=self.emp2.uuid)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_shift_summary_and_sanity_checks(self) -> None:
        clean = _sample_shift()
        summary = calculate_shift_summary(clean)
        self.assertAlmostEqual(summary.total_duration_ms / 3_600_000.0, 9.0, places=2)
        self.assertAlmostEqual(summary.break_ms / 3_600_000.0, 1.25, places=2)
        self.assertAlmostEqual(summary.readiness_ms / 3_600_000.0, 2.25, places=2)
        self.assertAlmostEqual(summary.wage_hours_ms / 3_600_000.0, 5.50, places=2)
        self.assertAlmostEqual(summary.vehicle_km, 333.0, places=1)
        self.assertAlmostEqual(summary.clock_used_km, 180.0, places=1)
        # Invoice ride paid_price must be forced to 0.0; deposit (10) + cash (35) = 45 collected
        assert clean.events[0].ride_data is not None
        self.assertEqual(clean.events[0].ride_data.paid_price, 0.0)
        self.assertAlmostEqual(summary.sum_invoice_worth, 55.55, places=2)
        self.assertAlmostEqual(summary.sum_cash_paid, 35.00, places=2)
        self.assertAlmostEqual(summary.sum_deposit, 10.00, places=2)
        self.assertAlmostEqual(summary.sum_collected, 45.00, places=2)
        self.assertEqual(summary.warnings, [])

        # Introduce mismatches -> sanity checks should catch all 3
        clean.rides_counter_end = 104  # 4 vs 2 logged
        clean.price_counter_end = 1120.00  # 120 vs 90.55 logged
        assert clean.events[0].ride_data is not None
        clean.events[0].ride_data.destination = ""
        bad_summary = calculate_shift_summary(clean)
        codes = {w.code for w in bad_summary.warnings}
        self.assertIn("RIDES_MISMATCH", codes)
        self.assertIn("PRICE_MISMATCH", codes)
        self.assertIn("MISSING_ADDRESSES", codes)

        # Time plausibility checks: overlapping event + event outside shift + duration > shift
        time_bad = _sample_shift("sh-time-bad")
        # Make break overlap readiness & exceed shift end
        time_bad.events[2].end_time = time_bad.start_time + 12 * 3_600_000
        tb_summary = calculate_shift_summary(time_bad)
        tb_codes = {w.code for w in tb_summary.warnings}
        self.assertIn("DURATION_EXCEEDS_SHIFT", tb_codes)
        self.assertIn("EVENT_OUTSIDE_SHIFT", tb_codes)
        self.assertIn("OVERLAPPING_EVENTS", tb_codes)

    def test_shifts_sync_edit_protection_and_404_fallback(self) -> None:
        state: dict[str, Any] = {
            "enabled": True,
            "shifts": [_sample_shift("sh-1", updated_at=2000).to_dto()],
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/api/v1/shifts"):
                    if not state["enabled"]:
                        self._send(404, {"error": "NOT_FOUND", "message": "Not implemented"})
                        return
                    if self.headers.get("Authorization") != "Bearer tok-112":
                        self._send(401, {"error": "UNAUTHORIZED", "message": "Bad token"})
                        return
                    self._send(200, {"serverTime": now_ms(), "shifts": state["shifts"]})
                    return
                self._send(404, {"error": "NOT_FOUND", "message": "Unknown"})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            dev = self.db.save_device(
                PairedDevice(
                    device_id="dev-112",
                    device_name="Pixel 8",
                    last_host="127.0.0.1",
                    port=port,
                    sync_token="tok-112",
                    employee_uuid=self.emp1.uuid,
                    is_allowed=True,
                )
            )

            # 404 fallback
            state["enabled"] = False
            res_404 = TdaSyncClient.from_device(dev).sync_shifts_for_device(self.db, dev)
            self.assertFalse(res_404.supported)

            # Real import
            state["enabled"] = True
            res1 = TdaSyncClient.from_device(dev).sync_shifts_for_device(self.db, dev)
            self.assertTrue(res1.supported)
            self.assertEqual(res1.shifts_imported, 1)
            loaded = self.db.get_shift_with_events("sh-1")
            assert loaded is not None
            self.assertEqual(loaded.employee_uuid, self.emp1.uuid)
            self.assertEqual(len(loaded.events), 4)
            self.assertIsNotNone(loaded.raw_json)

            # Mark REVIEWED on PC -> re-sync MUST NOT overwrite!
            self.db.set_shift_status("sh-1", "REVIEWED")
            modified = _sample_shift("sh-1", updated_at=9999)
            modified.company_name = "Phone Overwrite Attempt"
            state["shifts"] = [modified.to_dto()]

            dev_fresh = self.db.get_device(dev.uuid)
            assert dev_fresh is not None
            res2 = TdaSyncClient.from_device(dev_fresh).sync_shifts_for_device(self.db, dev_fresh)
            self.assertEqual(res2.shifts_skipped_edited, 1)
            protected = self.db.get_shift_with_events("sh-1")
            assert protected is not None
            self.assertEqual(protected.company_name, "Taxi Muster")
            self.assertEqual(protected.status, "REVIEWED")
        finally:
            server.shutdown()
            server.server_close()

    def test_driver_isolation_and_shifts_view_gui(self) -> None:
        dev1 = self.db.save_device(
            PairedDevice(
                device_id="dev-1",
                device_name="Phone 1",
                last_host="127.0.0.1",
                port=8080,
                sync_token="t1",
                employee_uuid=self.emp1.uuid,
            )
        )
        dev2 = self.db.save_device(
            PairedDevice(
                device_id="dev-2",
                device_name="Phone 2",
                last_host="127.0.0.1",
                port=8080,
                sync_token="t2",
                employee_uuid=self.emp2.uuid,
            )
        )
        self.db.import_shifts_for_device(dev1.uuid, self.emp1.uuid, dev1.device_id, [_sample_shift("sh-d1")], 1000)
        self.db.import_shifts_for_device(dev2.uuid, self.emp2.uuid, dev2.device_id, [_sample_shift("sh-d2")], 1000)

        # Driver 1 sees ONLY sh-d1
        win_d1 = MainWindow(
            current_user=self.driver1,
            db=self.db,
            config_path=self.root / "cfg.json",
            enable_live_monitor=False,
        )
        self.assertEqual(win_d1.shifts_view.shifts_table.rowCount(), 1)
        self.assertEqual(win_d1.shifts_view.events_table.rowCount(), 4)
        win_d1.close()

        # Admin sees BOTH shifts
        win_admin = MainWindow(
            current_user=self.admin,
            db=self.db,
            config_path=self.root / "cfg.json",
            enable_live_monitor=False,
        )
        self.assertEqual(win_admin.shifts_view.shifts_table.rowCount(), 2)
        win_admin.close()

    def test_disqualify_edit_reset_and_is_sent_lock(self) -> None:
        dev1 = self.db.save_device(
            PairedDevice(
                device_id="dev-1",
                device_name="Phone 1",
                last_host="127.0.0.1",
                port=8080,
                sync_token="t1",
                employee_uuid=self.emp1.uuid,
            )
        )
        self.db.import_shifts_for_device(
            dev1.uuid, self.emp1.uuid, dev1.device_id, [_sample_shift("sh-edit")], 1000
        )

        # 1. Disqualify requires a non-empty reason
        with self.assertRaises(ValueError):
            self.db.disqualify_shift("sh-edit", "   ")

        self.assertTrue(self.db.disqualify_shift("sh-edit", "Accidental test shift"))
        # Hidden by default
        self.assertEqual(len(self.db.list_shifts(employee_uuid=self.emp1.uuid)), 0)
        # Shown when include_disqualified=True
        shown = self.db.list_shifts(employee_uuid=self.emp1.uuid, include_disqualified=True)
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0].status, "DISQUALIFIED")
        self.assertEqual(shown[0].disqualified_reason, "Accidental test shift")

        # Re-sync from phone must NOT resurrect a disqualified shift
        _imp, _upd, skipped = self.db.import_shifts_for_device(
            dev1.uuid, self.emp1.uuid, dev1.device_id, [_sample_shift("sh-edit", updated_at=9999)], 2000
        )
        self.assertEqual(skipped, 1)

        # Cannot mark a disqualified shift as sent
        with self.assertRaises(ValueError):
            self.db.mark_shift_sent("sh-edit")

        # Restore brings it back
        self.assertTrue(self.db.restore_disqualified_shift("sh-edit"))
        restored = self.db.get_shift_with_events("sh-edit")
        assert restored is not None
        self.assertEqual(restored.status, "REVIEWED")
        self.assertEqual(restored.disqualified_reason, "")

        # 2. Edit shift details & counters via EditShiftDialog
        s_dlg = EditShiftDialog(restored)
        s_dlg.company_edit.setText("Taxi Muster GmbH")
        s_dlg.veh_end.setValue(123800.0)
        self.db.update_shift_details(s_dlg.build_updated_shift())
        s_dlg.close()

        # 3. Edit an event + add a new event + delete an event
        ev0 = restored.events[0]  # Invoice ride -> paid_price_spin must be disabled and 0.0!
        e_dlg = ShiftEventDialog(restored, contacts=[], templates=[], event=ev0)
        self.assertFalse(e_dlg.paid_price_spin.isEnabled())
        self.assertEqual(e_dlg.paid_price_spin.value(), 0.0)
        e_dlg.payer_edit.setText("AOK Niedersachsen")
        e_dlg.deposit_spin.setValue(5.00)
        built_ev = e_dlg.build_event()
        assert built_ev.ride_data is not None
        self.assertEqual(built_ev.ride_data.paid_price, 0.0)
        self.assertAlmostEqual(built_ev.ride_data.deposit, 5.00)
        self.db.save_shift_event("sh-edit", built_ev)
        e_dlg.close()

        added_ev = ShiftEvent(
            shift_uuid="sh-edit",
            type="BREAK",
            start_time=restored.start_time + 600_000,
            end_time=restored.start_time + 1_200_000,
            note="Manual break",
        )
        self.db.save_shift_event("sh-edit", added_ev)
        self.assertTrue(self.db.soft_delete_shift_event("sh-edit", added_ev.uuid))

        after_edit = self.db.get_shift_with_events("sh-edit")
        assert after_edit is not None
        self.assertEqual(after_edit.company_name, "Taxi Muster GmbH")
        self.assertAlmostEqual(after_edit.vehicle_counter_end, 123800.0)
        assert after_edit.events[0].ride_data is not None
        self.assertEqual(after_edit.events[0].ride_data.payer, "AOK Niedersachsen")

        # 4. Reset to raw restores original phone snapshot
        self.assertTrue(self.db.reset_shift_from_raw("sh-edit"))
        raw_again = self.db.get_shift_with_events("sh-edit")
        assert raw_again is not None
        self.assertEqual(raw_again.company_name, "Taxi Muster")
        self.assertEqual(raw_again.status, "IMPORTED")

        # 5. Mark as sent (is_sent = True) -> strictly locks ALL mutations in DB & GUI
        self.assertTrue(self.db.mark_shift_sent("sh-edit"))
        sent_shift = self.db.get_shift_with_events("sh-edit")
        assert sent_shift is not None
        self.assertTrue(sent_shift.is_sent)
        self.assertIsNotNone(sent_shift.sent_at)
        self.assertEqual(sent_shift.status, "FINALIZED")

        with self.assertRaises(ValueError):
            self.db.update_shift_details(sent_shift)
        with self.assertRaises(ValueError):
            self.db.save_shift_event("sh-edit", added_ev)
        with self.assertRaises(ValueError):
            self.db.soft_delete_shift_event("sh-edit", sent_shift.events[0].uuid)
        with self.assertRaises(ValueError):
            self.db.disqualify_shift("sh-edit", "Too late")
        with self.assertRaises(ValueError):
            self.db.reset_shift_from_raw("sh-edit")

        # GUI disables all edit controls when sent shift is selected
        win = MainWindow(
            current_user=self.driver1,
            db=self.db,
            config_path=self.root / "cfg.json",
            enable_live_monitor=False,
        )
        sv = win.shifts_view
        self.assertFalse(sv.edit_shift_btn.isEnabled())
        self.assertFalse(sv.add_ev_btn.isEnabled())
        self.assertFalse(sv.disqualify_btn.isEnabled())
        self.assertFalse(sv.sent_btn.isEnabled())
        self.assertFalse(sv.reset_raw_btn.isEnabled())
        self.assertFalse(sv.state_banner.isHidden())
        win.close()

    def test_shift_report_pdf_single_and_multipage(self) -> None:
        set_language("de")
        # 1. Single-page shift
        s_one = _sample_shift("sh-pdf-1")
        s_one.events[0].distance_meters = 17400.0
        entries_one = build_report_entries(s_one)
        self.assertTrue(entries_one[1].sublines[0].endswith(": 17,4\u00a0km"))
        pages_one = paginate_shift_entries(entries_one)
        self.assertEqual(len(pages_one), 1)
        pdf_one = self.root / "shift_one.pdf"
        export_shift_report_pdf(pdf_one, s_one)
        raw1 = pdf_one.read_bytes()
        self.assertTrue(raw1.startswith(b"%PDF-"))
        self.assertGreater(len(raw1), 3000)

        # 2. Multi-page shift (20 rides -> must paginate into >= 2 pages with subtotals!)
        s_many = _sample_shift("sh-pdf-many")
        base_t = s_many.start_time + 15 * 60_000
        s_many.events = [
            ShiftEvent(
                uuid=f"many-ev-{i}",
                shift_uuid=s_many.uuid,
                type="TAXI",
                start_time=base_t + i * 20 * 60_000,
                end_time=base_t + (i * 20 + 15) * 60_000,
                ride_data=RideData(
                    passenger=f"Kunde {i}",
                    payer="AOK" if i % 2 == 0 else "",
                    start="Hauptstraße 12, 12345 Musterdorf",
                    destination="Klinikstraße 35, 12346 Musterstadt",
                    type_payment="Invoice" if i % 2 == 0 else "Cash",
                    clock_price=42.50,
                    paid_price=0.0 if i % 2 == 0 else 42.50,
                    wait_time_seconds=180 if i % 3 == 0 else 0,
                ),
            )
            for i in range(20)
        ]
        pages_many = paginate_shift_entries(build_report_entries(s_many))
        self.assertGreaterEqual(len(pages_many), 2)
        self.assertAlmostEqual(
            sum(p.page_invoice_sum for p in pages_many), 10 * 42.50, places=2
        )
        self.assertAlmostEqual(
            sum(p.page_cash_sum for p in pages_many), 10 * 42.50, places=2
        )
        pdf_many = self.root / "shift_many.pdf"
        export_shift_report_pdf(pdf_many, s_many)
        raw2 = pdf_many.read_bytes()
        self.assertTrue(raw2.startswith(b"%PDF-"))
        self.assertGreater(len(raw2), 4000)

    def test_wait_stops_roundtrip_editor_and_pdf(self) -> None:
        from PySide6.QtCore import QDate, QTime

        # 1. Backwards compatibility: legacy RideData without waitStops defaults cleanly to []
        legacy_rd = RideData.from_dto({"passenger": "Alt", "typePayment": "Cash", "paidPrice": 10.0})
        self.assertEqual(legacy_rd.wait_stops, [])
        null_rd = RideData.from_dto({"passenger": "Null", "waitStops": None})
        self.assertEqual(null_rd.wait_stops, [])

        # 2. WaitStop duration calculation + DTO roundtrip + SQLite persistence
        ws_start = int(datetime(2026, 12, 14, 14, 25).timestamp() * 1000)
        ws_end = int(datetime(2026, 12, 14, 14, 41).timestamp() * 1000)
        ws = WaitStop(
            start_time=ws_start,
            end_time=ws_end,
            location="Apotheke am Markt, Musterstadt",
            lat=53.2314,
            lng=7.4521,
        )
        self.assertEqual(ws.duration_seconds(), 16 * 60)
        self.assertEqual(WaitStop(start_time=ws_start, end_time=None).duration_ms(ws_end), 16 * 60_000)

        dev1 = self.db.save_device(
            PairedDevice(
                device_id="dev-ws",
                device_name="Phone WS",
                last_host="127.0.0.1",
                port=8080,
                sync_token="tok-ws",
                employee_uuid=self.emp1.uuid,
            )
        )
        sh = _sample_shift("sh-ws")
        assert sh.events[0].ride_data is not None
        sh.events[0].ride_data.wait_stops = [ws]
        sh.events[0].ride_data.wait_time_seconds = 963
        self.db.import_shifts_for_device(dev1.uuid, self.emp1.uuid, dev1.device_id, [sh], 1000)

        loaded = self.db.get_shift_with_events("sh-ws")
        assert loaded is not None and loaded.events[0].ride_data is not None
        self.assertEqual(len(loaded.events[0].ride_data.wait_stops), 1)
        loaded_ws = loaded.events[0].ride_data.wait_stops[0]
        self.assertEqual(loaded_ws.location, "Apotheke am Markt, Musterstadt")
        self.assertAlmostEqual(loaded_ws.lat or 0.0, 53.2314, places=4)
        self.assertEqual(loaded_ws.duration_seconds(), 960)

        # 3. ShiftEventDialog + WaitStopDialog preserve and edit wait stops
        ev_dlg = ShiftEventDialog(loaded, contacts=[], templates=[], event=loaded.events[0])
        self.assertEqual(ev_dlg.wait_stops_table.rowCount(), 1)
        ws_dlg = WaitStopDialog(QDate(2026, 12, 14), ws_start)
        ws_dlg.start_picker.setTime(QTime(15, 0))
        ws_dlg.end_picker.setTime(QTime(15, 12))
        ws_dlg.location_edit.setText("Praxis Dr. Meyer")
        ws2 = ws_dlg.build_wait_stop()
        ws_dlg.close()
        ev_dlg._wait_stops.append(ws2)
        ev_dlg._refresh_wait_stops_table()
        self.assertEqual(ev_dlg.wait_stops_table.rowCount(), 2)
        built_ev = ev_dlg.build_event()
        ev_dlg.close()
        assert built_ev.ride_data is not None
        self.assertEqual(len(built_ev.ride_data.wait_stops), 2)
        self.assertEqual(built_ev.ride_data.wait_stops[1].location, "Praxis Dr. Meyer")

        # 4. Shift Report PDF renders explicit Waittime Stops cleanly (German)
        set_language("de")
        loaded.events[0] = built_ev
        entries = build_report_entries(loaded)
        ride_subs = entries[1].sublines
        self.assertTrue(
            any("Wartezeit: 14:25–14:41 (16 Min.) · Apotheke am Markt, Musterstadt" in s for s in ride_subs),
            ride_subs,
        )
        self.assertTrue(
            any("Wartezeit: 15:00–15:12 (12 Min.) · Praxis Dr. Meyer" in s for s in ride_subs),
            ride_subs,
        )
        # Should NOT duplicate generic "Wartezeit:" when explicit waitStops are present (exact 2 lines)
        self.assertEqual(len([s for s in ride_subs if s.startswith("Wartezeit:")]), 2, ride_subs)
        pdf_ws = self.root / "shift_ws.pdf"
        export_shift_report_pdf(pdf_ws, loaded)
        self.assertTrue(pdf_ws.read_bytes().startswith(b"%PDF-"))

    def test_split_overlong_multiday_shift(self) -> None:
        dev1 = self.db.save_device(
            PairedDevice(
                device_id="dev-split",
                device_name="Phone Split",
                last_host="127.0.0.1",
                port=8080,
                sync_token="tok-split",
                employee_uuid=self.emp1.uuid,
            )
        )
        # Simulate a forgotten-end-shift spanning Dec 23 06:00 -> Dec 25 11:00 (53 hours)
        d1_start = int(datetime(2026, 12, 23, 6, 0).timestamp() * 1000)
        d1_ev1_s = int(datetime(2026, 12, 23, 7, 0).timestamp() * 1000)
        d1_ev1_e = int(datetime(2026, 12, 23, 7, 30).timestamp() * 1000)
        d1_ev2_s = int(datetime(2026, 12, 23, 15, 0).timestamp() * 1000)
        d1_ev2_e = int(datetime(2026, 12, 23, 16, 15).timestamp() * 1000)

        d2_ev3_s = int(datetime(2026, 12, 25, 7, 45).timestamp() * 1000)
        d2_ev3_e = int(datetime(2026, 12, 25, 8, 20).timestamp() * 1000)
        d2_ev4_s = int(datetime(2026, 12, 25, 10, 0).timestamp() * 1000)
        d2_ev4_e = int(datetime(2026, 12, 25, 10, 40).timestamp() * 1000)
        d2_end = int(datetime(2026, 12, 25, 11, 0).timestamp() * 1000)

        monster = Shift(
            uuid="sh-53h",
            start_time=d1_start,
            end_time=d2_end,
            company_name="Taxi Muster GmbH",
            driver_name="Mustermann, Max",
            driver_id="112",
            vehicle_number="AA XX 111",
            vehicle_counter_start=274000.0,
            vehicle_counter_end=274500.0,
            clock_counter_start=0.0,
            clock_counter_end=0.0,  # unused -> must stay 0.0!
            clock_counter_used_start=100.0,
            clock_counter_used_end=150.4,
            rides_counter_start=10,
            rides_counter_end=15,
            price_counter_start=1000.00,
            price_counter_end=1350.50,
            events=[
                ShiftEvent(uuid="ev-1", shift_uuid="sh-53h", type="TAXI", start_time=d1_ev1_s, end_time=d1_ev1_e, ride_data=RideData(passenger="Day1 A")),
                ShiftEvent(uuid="ev-2", shift_uuid="sh-53h", type="TAXI", start_time=d1_ev2_s, end_time=d1_ev2_e, ride_data=RideData(passenger="Day1 B")),
                ShiftEvent(uuid="ev-3", shift_uuid="sh-53h", type="TAXI", start_time=d2_ev3_s, end_time=d2_ev3_e, ride_data=RideData(passenger="Day2 C")),
                ShiftEvent(uuid="ev-4", shift_uuid="sh-53h", type="TAXI", start_time=d2_ev4_s, end_time=d2_ev4_e, ride_data=RideData(passenger="Day2 D")),
            ],
        )
        self.db.import_shifts_for_device(dev1.uuid, self.emp1.uuid, dev1.device_id, [monster], 1000)
        loaded = self.db.get_shift_with_events("sh-53h")
        assert loaded is not None

        # Auto-suggestion picks index 2 (first event on Dec 25)
        self.assertEqual(suggest_split_index(loaded.events), 2)
        dlg = SplitShiftDialog(loaded)
        self.assertEqual(dlg.split_event_uuid(), "ev-3")
        self.assertEqual(dlg.shift1_end_ms(), d1_ev2_e)
        self.assertEqual(dlg.shift2_start_ms(), d2_ev3_s)

        s1, s2 = self.db.split_shift(
            loaded.uuid,
            split_event_uuid=dlg.split_event_uuid(),
            shift1_end_time=dlg.shift1_end_ms(),
            shift2_start_time=dlg.shift2_start_ms(),
        )
        dlg.close()

        # Verify Shift 1 & Shift 2 structure
        self.assertEqual(s1.uuid, "sh-53h")
        self.assertNotEqual(s2.uuid, "sh-53h")
        self.assertEqual(s1.status, "REVIEWED")
        self.assertEqual(s2.status, "REVIEWED")
        self.assertEqual(len(s1.events), 2)
        self.assertEqual(len(s2.events), 2)
        self.assertEqual(s1.end_time, d1_ev2_e)
        self.assertEqual(s2.start_time, d2_ev3_s)
        self.assertEqual(s2.end_time, d2_end)

        # Midpoint counters split mathematically in half (unused 0/0 stays 0.0)
        self.assertAlmostEqual(s1.vehicle_counter_start, 274000.0)
        self.assertAlmostEqual(s1.vehicle_counter_end, 274250.0)
        self.assertAlmostEqual(s2.vehicle_counter_start, 274250.0)
        self.assertAlmostEqual(s2.vehicle_counter_end, 274500.0)
        self.assertAlmostEqual(s1.clock_counter_end, 0.0)
        self.assertAlmostEqual(s2.clock_counter_start, 0.0)
        self.assertAlmostEqual(s1.clock_counter_used_end, 125.2)
        self.assertAlmostEqual(s2.clock_counter_used_start, 125.2)
        self.assertEqual(s1.rides_counter_end, 12)
        self.assertEqual(s2.rides_counter_start, 12)
        self.assertAlmostEqual(s1.price_counter_end, 1175.25)
        self.assertAlmostEqual(s2.price_counter_start, 1175.25)

        # Future phone sync must NOT resurrect or overwrite the split Shift 1
        _imp, _upd, skipped = self.db.import_shifts_for_device(
            dev1.uuid, self.emp1.uuid, dev1.device_id, [monster], 2000
        )
        self.assertEqual(skipped, 1)

        # Locked (is_sent) shift cannot be split
        self.db.mark_shift_sent(s2.uuid)
        with self.assertRaises(ValueError):
            self.db.split_shift(s2.uuid, s2.events[1].uuid, s2.events[0].end_time, s2.events[1].start_time)

    def test_efficiency_overview_max_20_and_view(self) -> None:
        from tda_office.core.efficiency_calc import compute_efficiency_overview
        from tda_office.gui.efficiency_view import EfficiencyView

        # Empty input -> clean zero overview
        empty = compute_efficiency_overview([])
        self.assertEqual(empty.shift_count, 0)
        self.assertEqual(empty.points, [])

        # Build 24 valid shifts + 1 disqualified shift -> must pick newest 20 in chronological order
        shifts = []
        base_day = int(datetime(2026, 11, 1, 6, 0).timestamp() * 1000)
        for i in range(25):
            st = base_day + i * 24 * 3600 * 1000
            et = st + 9 * 3600 * 1000  # 9h total
            sh = Shift(
                uuid=f"eff-sh-{i:02d}",
                start_time=st,
                end_time=et,
                vehicle_counter_start=10000.0 + i * 200.0,
                vehicle_counter_end=10000.0 + (i + 1) * 200.0,  # 200 km each
                status="DISQUALIFIED" if i == 24 else "REVIEWED",
                events=[
                    ShiftEvent(
                        uuid=f"eff-ev-r-{i}",
                        shift_uuid=f"eff-sh-{i:02d}",
                        type="TAXI",
                        start_time=st + 3600 * 1000,
                        end_time=st + 2 * 3600 * 1000,
                        ride_data=RideData(
                            passenger="A",
                            type_payment="Invoice",
                            clock_price=300.0,
                            paid_price=0.0,
                        ),
                    ),
                    ShiftEvent(
                        uuid=f"eff-ev-c-{i}",
                        shift_uuid=f"eff-sh-{i:02d}",
                        type="TAXI",
                        start_time=st + 3 * 3600 * 1000,
                        end_time=st + 4 * 3600 * 1000,
                        ride_data=RideData(
                            passenger="B",
                            type_payment="Cash",
                            clock_price=100.0,
                            paid_price=100.0,
                        ),
                    ),
                    ShiftEvent(
                        uuid=f"eff-ev-rdy-{i}",
                        shift_uuid=f"eff-sh-{i:02d}",
                        type="READINESS",
                        start_time=st + 5 * 3600 * 1000,
                        end_time=st + 6 * 3600 * 1000,  # 1h readiness -> 8h work
                    ),
                ],
            )
            shifts.append(sh)

        ov = compute_efficiency_overview(shifts, limit=20)
        self.assertEqual(ov.shift_count, 20)
        # Disqualified shift #24 excluded -> newest 20 are indices 4..23, ordered chronologically
        self.assertEqual(ov.points[0].shift_uuid, "eff-sh-04")
        self.assertEqual(ov.points[-1].shift_uuid, "eff-sh-23")
        # Each shift: 400 € sales (300 Invoice + 100 Cash), 200 km -> 2.00 €/km; 8h work -> 50.00 €/h
        self.assertAlmostEqual(ov.total_sales, 20 * 400.0, places=2)
        self.assertAlmostEqual(ov.total_invoice, 20 * 300.0, places=2)
        self.assertAlmostEqual(ov.total_cash, 20 * 100.0, places=2)
        self.assertAlmostEqual(ov.total_vehicle_km, 20 * 200.0, places=2)
        self.assertAlmostEqual(ov.avg_eur_per_km, 2.00, places=2)
        self.assertAlmostEqual(ov.avg_eur_per_work_hour, 50.00, places=2)
        # 8h work vs 1h readiness -> 8 / 9 = 88.89%
        self.assertAlmostEqual(ov.productive_pct, 800.0 / 9.0, places=2)

        # Smoke test EfficiencyView widget in Driver mode
        dev1 = self.db.save_device(
            PairedDevice(
                device_id="dev-eff",
                device_name="Phone Eff",
                last_host="127.0.0.1",
                port=8080,
                sync_token="tok-eff",
                employee_uuid=self.emp1.uuid,
            )
        )
        self.db.import_shifts_for_device(
            dev1.uuid, self.emp1.uuid, dev1.device_id, [shifts[0], shifts[1]], 1000
        )
        view = EfficiencyView(self.db, self.driver1)
        self.assertEqual(view._overview.shift_count, 2)
        view.resize(980, 680)
        view.grab()
        view.close()


if __name__ == "__main__":
    unittest.main()
