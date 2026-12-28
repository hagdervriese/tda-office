"""Shifts Viewer & Editor (Milestone 2A + 2B-1): Disqualify, Full Edit, and isSent Lock."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTime, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.config import load_config, open_pdf_file, resolve_pdf_output_dir
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import (
    format_duration,
    label_event_type,
    label_payment,
    label_shift_status,
    label_vehicle,
    t,
)
from tda_office.core.models import (
    VALID_EVENT_TYPES,
    VALID_PAYMENT_TYPES,
    VALID_VEHICLE_TYPES,
    Address,
    RideData,
    RideTemplate,
    Shift,
    ShiftEvent,
    UserAccount,
    WaitStop,
)
from tda_office.core.shift_calc import ShiftSanityWarning, calculate_shift_summary
from tda_office.core.shift_report_pdf import export_shift_report_pdf
from tda_office.gui.address_picker import (
    attach_address_completer,
    attach_passenger_completer,
    pick_contact_dialog,
)
from tda_office.gui.time_picker import TimePickerWidget


def _fmt_hours(ms: int) -> str:
    return f"{ms / 3_600_000.0:.2f}"


def _fmt_money(amount: float) -> str:
    return f"{amount:.2f} €"


def _fmt_km(val: float) -> str:
    if abs(val - round(val)) < 0.005:
        return f"{val:.0f}"
    return f"{val:.1f}"


def _fmt_time(ms: int | None) -> str:
    if not ms:
        return "…"
    return datetime.fromtimestamp(ms / 1000.0).strftime("%H:%M")


def _fmt_dt(ms: int | None) -> str:
    if not ms:
        return "—"
    return datetime.fromtimestamp(ms / 1000.0).strftime("%d.%m.%Y %H:%M")


def _translate_warning(w: ShiftSanityWarning) -> str:
    if w.code == "DURATION_EXCEEDS_SHIFT":
        return t(
            "shifts.sanity.duration_exceeds",
            used=format_duration(int(w.params.get("used_ms", 0))),
            total=format_duration(int(w.params.get("total_ms", 0))),
        )
    mapping = {
        "ACTIVE_SHIFT": "shifts.sanity.active",
        "MISSING_END_COUNTERS": "shifts.sanity.missing_end",
        "NEGATIVE_COUNTER": "shifts.sanity.negative",
        "RIDES_MISMATCH": "shifts.sanity.rides_mismatch",
        "PRICE_MISMATCH": "shifts.sanity.price_mismatch",
        "MISSING_ADDRESSES": "shifts.sanity.missing_addr",
        "EVENT_OUTSIDE_SHIFT": "shifts.sanity.event_outside",
        "OVERLAPPING_EVENTS": "shifts.sanity.overlapping",
    }
    key = mapping.get(w.code)
    return t(key, **w.params) if key else w.code


# ======================================================================
# Edit Shift Header & Counters Dialog
# ======================================================================
class EditShiftDialog(QDialog):
    """Edit shift start/end times, company/driver/vehicle metadata, and all counters."""

    def __init__(self, shift: Shift, parent=None) -> None:
        super().__init__(parent)
        self._shift = shift
        self.setWindowTitle(t("shifts.dlg.shift_title"))
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        dt_start = datetime.fromtimestamp(shift.start_time / 1000.0)
        start_row = QHBoxLayout()
        self.start_date = QDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("dd.MM.yyyy")
        self.start_date.setDate(QDate(dt_start.year, dt_start.month, dt_start.day))
        self.start_time = TimePickerWidget(QTime(dt_start.hour, dt_start.minute), self)
        start_row.addWidget(self.start_date)
        start_row.addWidget(self.start_time, 1)
        form.addRow(t("shifts.dlg.start_time"), start_row)

        self.has_end_check = QCheckBox(t("shifts.dlg.has_end"))
        self.has_end_check.setChecked(shift.end_time is not None)
        dt_end = (
            datetime.fromtimestamp(shift.end_time / 1000.0)
            if shift.end_time is not None
            else dt_start
        )
        end_row = QHBoxLayout()
        self.end_date = QDateEdit()
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("dd.MM.yyyy")
        self.end_date.setDate(QDate(dt_end.year, dt_end.month, dt_end.day))
        self.end_time = TimePickerWidget(QTime(dt_end.hour, dt_end.minute), self)
        end_row.addWidget(self.has_end_check)
        end_row.addWidget(self.end_date)
        end_row.addWidget(self.end_time, 1)
        self.has_end_check.toggled.connect(self._toggle_end_enabled)
        self._toggle_end_enabled(self.has_end_check.isChecked())
        form.addRow(t("shifts.dlg.end_time"), end_row)

        self.company_edit = QLineEdit(shift.company_name)
        self.driver_id_edit = QLineEdit(shift.driver_id)
        self.driver_name_edit = QLineEdit(shift.driver_name)
        self.vehicle_edit = QLineEdit(shift.vehicle_number)

        form.addRow(t("shifts.dlg.company"), self.company_edit)
        form.addRow(t("shifts.dlg.driver_id"), self.driver_id_edit)
        form.addRow(t("shifts.dlg.driver_name"), self.driver_name_edit)
        form.addRow(t("shifts.dlg.vehicle"), self.vehicle_edit)
        layout.addLayout(form)

        # Counters Grid
        group = QGroupBox(t("shifts.dlg.counters_group"), self)
        grid = QGridLayout(group)
        grid.addWidget(QLabel(""), 0, 0)
        grid.addWidget(QLabel(f"<b>{t('shifts.detail.row_start')}</b>"), 0, 1)
        grid.addWidget(QLabel(f"<b>{t('shifts.detail.row_end')}</b>"), 0, 2)

        self.veh_start = self._km_spin(shift.vehicle_counter_start)
        self.veh_end = self._km_spin(shift.vehicle_counter_end)
        self.clk_start = self._km_spin(shift.clock_counter_start)
        self.clk_end = self._km_spin(shift.clock_counter_end)
        self.used_start = self._km_spin(shift.clock_counter_used_start)
        self.used_end = self._km_spin(shift.clock_counter_used_end)

        self.rides_start = QSpinBox()
        self.rides_start.setRange(0, 9_999_999)
        self.rides_start.setValue(int(shift.rides_counter_start))
        self.rides_end = QSpinBox()
        self.rides_end.setRange(0, 9_999_999)
        self.rides_end.setValue(int(shift.rides_counter_end))

        self.price_start = self._money_spin(shift.price_counter_start)
        self.price_end = self._money_spin(shift.price_counter_end)

        counter_rows = [
            (t("shifts.detail.col_veh"), self.veh_start, self.veh_end),
            (t("shifts.detail.col_clk"), self.clk_start, self.clk_end),
            (t("shifts.detail.col_used"), self.used_start, self.used_end),
            (t("shifts.detail.col_rides"), self.rides_start, self.rides_end),
            (t("shifts.detail.col_price"), self.price_start, self.price_end),
        ]
        for idx, (lbl, w_start, w_end) in enumerate(counter_rows, start=1):
            grid.addWidget(QLabel(lbl), idx, 0)
            grid.addWidget(w_start, idx, 1)
            grid.addWidget(w_end, idx, 2)

        layout.addWidget(group)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _km_spin(val: float) -> QDoubleSpinBox:
        sb = QDoubleSpinBox()
        sb.setRange(0.0, 9_999_999.9)
        sb.setDecimals(1)
        sb.setValue(float(val))
        return sb

    @staticmethod
    def _money_spin(val: float) -> QDoubleSpinBox:
        sb = QDoubleSpinBox()
        sb.setRange(0.0, 9_999_999.99)
        sb.setDecimals(2)
        sb.setSuffix(" €")
        sb.setValue(float(val))
        return sb

    def _toggle_end_enabled(self, enabled: bool) -> None:
        self.end_date.setEnabled(enabled)
        self.end_time.setEnabled(enabled)

    def build_updated_shift(self) -> Shift:
        sd = self.start_date.date()
        st = self.start_time.time()
        start_ms = int(datetime(sd.year(), sd.month(), sd.day(), st.hour(), st.minute()).timestamp() * 1000)

        end_ms: int | None = None
        if self.has_end_check.isChecked():
            ed = self.end_date.date()
            et = self.end_time.time()
            end_ms = int(datetime(ed.year(), ed.month(), ed.day(), et.hour(), et.minute()).timestamp() * 1000)

        return Shift(
            uuid=self._shift.uuid,
            employee_uuid=self._shift.employee_uuid,
            device_id=self._shift.device_id,
            start_time=start_ms,
            end_time=end_ms,
            company_name=self.company_edit.text().strip(),
            driver_name=self.driver_name_edit.text().strip(),
            driver_id=self.driver_id_edit.text().strip(),
            vehicle_number=self.vehicle_edit.text().strip(),
            vehicle_counter_start=self.veh_start.value(),
            vehicle_counter_end=self.veh_end.value(),
            clock_counter_start=self.clk_start.value(),
            clock_counter_end=self.clk_end.value(),
            clock_counter_used_start=self.used_start.value(),
            clock_counter_used_end=self.used_end.value(),
            rides_counter_start=self.rides_start.value(),
            rides_counter_end=self.rides_end.value(),
            price_counter_start=self.price_start.value(),
            price_counter_end=self.price_end.value(),
            status=self._shift.status,
            is_sent=self._shift.is_sent,
            sent_at=self._shift.sent_at,
            disqualified_at=self._shift.disqualified_at,
            disqualified_reason=self._shift.disqualified_reason,
            raw_json=self._shift.raw_json,
            updated_at=self._shift.updated_at,
            deleted_at=self._shift.deleted_at,
            events=self._shift.events,
        )


# ======================================================================
# Add / Edit Customer Wait Stop Dialog
# ======================================================================
class WaitStopDialog(QDialog):
    """Add or edit one customer-requested WaitStop inside a TAXI ride."""

    def __init__(
        self,
        base_date: QDate,
        default_start_ms: int,
        wait_stop: WaitStop | None = None,
        contacts: list[Address] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._base_date = base_date
        self._existing = wait_stop
        self._contacts = contacts or []
        self.setWindowTitle(
            t("shifts.dlg.ws_edit_title") if wait_stop else t("shifts.dlg.ws_new_title")
        )
        self.setMinimumWidth(460)

        init_start_ms = wait_stop.start_time if wait_stop else default_start_ms
        init_end_ms = (
            wait_stop.end_time
            if (wait_stop and wait_stop.end_time is not None)
            else init_start_ms + 10 * 60_000
        )
        dt_s = datetime.fromtimestamp(init_start_ms / 1000.0)
        dt_e = datetime.fromtimestamp(init_end_ms / 1000.0)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.start_picker = TimePickerWidget(QTime(dt_s.hour, dt_s.minute), self)
        self.end_picker = TimePickerWidget(QTime(dt_e.hour, dt_e.minute), self)
        loc_row = QHBoxLayout()
        self.location_edit = QLineEdit(wait_stop.location if wait_stop else "")
        self.location_edit.setPlaceholderText(t("shifts.dlg.ws_loc_ph"))
        attach_address_completer(self.location_edit, self._contacts)
        loc_row.addWidget(self.location_edit, 1)
        if self._contacts:
            pick_loc = QPushButton(t("common.pick"))
            pick_loc.clicked.connect(self._pick_location)
            loc_row.addWidget(pick_loc)

        form.addRow(t("shifts.dlg.ev_start"), self.start_picker)
        form.addRow(t("shifts.dlg.ev_end"), self.end_picker)
        form.addRow(t("shifts.dlg.ws_location"), loc_row)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _pick_location(self) -> None:
        contact = pick_contact_dialog(
            self._contacts,
            parent=self,
            initial_query=self.location_edit.text(),
        )
        if contact is not None and contact.formatted_address:
            self.location_edit.setText(contact.formatted_address)

    def build_wait_stop(self) -> WaitStop:
        qd = self._base_date
        st = self.start_picker.time()
        et = self.end_picker.time()
        start_ms = int(datetime(qd.year(), qd.month(), qd.day(), st.hour(), st.minute()).timestamp() * 1000)
        end_ms = int(datetime(qd.year(), qd.month(), qd.day(), et.hour(), et.minute()).timestamp() * 1000)
        if end_ms < start_ms:
            end_ms += 24 * 3600 * 1000
        return WaitStop(
            start_time=start_ms,
            end_time=end_ms,
            location=self.location_edit.text().strip(),
            lat=self._existing.lat if self._existing else None,
            lng=self._existing.lng if self._existing else None,
        )


# ======================================================================
# Add / Edit Shift Event Dialog
# ======================================================================
class ShiftEventDialog(QDialog):
    """Add or edit any ShiftEvent (TAXI ride, BREAK, READINESS, WAITTIME)."""

    def __init__(
        self,
        shift: Shift,
        contacts: list[Address],
        templates: list[RideTemplate],
        event: ShiftEvent | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._shift = shift
        self._contacts = contacts
        self._templates = templates
        self._event = event
        self.setWindowTitle(t("shifts.dlg.ev_edit") if event else t("shifts.dlg.ev_new"))
        self.setMinimumWidth(580)

        init_start_ms = event.start_time if event else shift.start_time
        init_end_ms = event.end_time if event else (init_start_ms + 15 * 60_000)
        dt_start = datetime.fromtimestamp(init_start_ms / 1000.0)
        dt_end = datetime.fromtimestamp(init_end_ms / 1000.0)
        rd = event.ride_data if (event and event.ride_data) else RideData()

        layout = QVBoxLayout(self)
        top_form = QFormLayout()

        self.type_combo = QComboBox()
        for code in VALID_EVENT_TYPES:
            self.type_combo.addItem(label_event_type(code), code)
        if event:
            idx = self.type_combo.findData(event.type)
            if idx >= 0:
                self.type_combo.setCurrentIndex(idx)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        top_form.addRow(t("shifts.dlg.ev_type"), self.type_combo)

        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_edit.setDate(QDate(dt_start.year, dt_start.month, dt_start.day))
        top_form.addRow(t("shifts.dlg.ev_date"), self.date_edit)

        self.start_picker = TimePickerWidget(QTime(dt_start.hour, dt_start.minute), self)
        self.end_picker = TimePickerWidget(QTime(dt_end.hour, dt_end.minute), self)
        top_form.addRow(t("shifts.dlg.ev_start"), self.start_picker)
        top_form.addRow(t("shifts.dlg.ev_end"), self.end_picker)

        self.dist_spin = QDoubleSpinBox()
        self.dist_spin.setRange(0.0, 9999.99)
        self.dist_spin.setDecimals(2)
        self.dist_spin.setSuffix(" km")
        self.dist_spin.setValue((event.distance_meters if event else 0.0) / 1000.0)
        top_form.addRow(t("shifts.dlg.ev_dist_km"), self.dist_spin)

        self.note_edit = QLineEdit(event.note if event else "")
        top_form.addRow(t("shifts.dlg.ev_note"), self.note_edit)
        layout.addLayout(top_form)

        # Ride details group (visible when type == TAXI)
        self.ride_group = QGroupBox(t("shifts.dlg.ride_group"), self)
        ride_lay = QVBoxLayout(self.ride_group)

        if templates:
            tpl_row = QHBoxLayout()
            tpl_row.addWidget(QLabel(t("preorders.dlg.fill_tpl")))
            self.tpl_combo: QComboBox | None = QComboBox()
            self.tpl_combo.addItem(t("preorders.dlg.select_tpl"), None)
            for tpl in templates:
                self.tpl_combo.addItem(tpl.template_name, tpl.uuid)
            apply_btn = QPushButton(t("common.apply"))
            apply_btn.clicked.connect(self._apply_template)
            tpl_row.addWidget(self.tpl_combo, 1)
            tpl_row.addWidget(apply_btn)
            ride_lay.addLayout(tpl_row)
        else:
            self.tpl_combo = None

        rform = QFormLayout()

        self.passenger_edit = QLineEdit(rd.passenger)
        attach_passenger_completer(self.passenger_edit, contacts)
        self.payer_edit = QLineEdit(rd.payer)

        start_row = QHBoxLayout()
        self.start_addr_edit = QLineEdit(rd.start)
        attach_address_completer(
            self.start_addr_edit,
            contacts,
            on_contact_picked=self._maybe_fill_passenger,
        )
        pick_start = QPushButton(t("common.pick"))
        pick_start.clicked.connect(
            lambda: self._pick_contact(self.start_addr_edit, fill_passenger=True)
        )
        start_row.addWidget(self.start_addr_edit, 1)
        start_row.addWidget(pick_start)

        dest_row = QHBoxLayout()
        self.dest_addr_edit = QLineEdit(rd.destination)
        attach_address_completer(self.dest_addr_edit, contacts)
        pick_dest = QPushButton(t("common.pick"))
        pick_dest.clicked.connect(
            lambda: self._pick_contact(self.dest_addr_edit, fill_passenger=False)
        )
        dest_row.addWidget(self.dest_addr_edit, 1)
        dest_row.addWidget(pick_dest)

        vp_row = QHBoxLayout()
        self.vehicle_combo = QComboBox()
        for code in VALID_VEHICLE_TYPES:
            self.vehicle_combo.addItem(label_vehicle(code), code)
        v_idx = self.vehicle_combo.findData(rd.type_vehicle)
        if v_idx >= 0:
            self.vehicle_combo.setCurrentIndex(v_idx)

        self.payment_combo = QComboBox()
        for code in VALID_PAYMENT_TYPES:
            self.payment_combo.addItem(label_payment(code), code)
        p_idx = self.payment_combo.findData(rd.type_payment)
        if p_idx >= 0:
            self.payment_combo.setCurrentIndex(p_idx)
        self.payment_combo.currentIndexChanged.connect(self._on_payment_changed)

        self.bulky_check = QCheckBox(t("preorders.dlg.bulky"))
        self.bulky_check.setChecked(bool(rd.is_bulky))
        vp_row.addWidget(self.vehicle_combo, 1)
        vp_row.addWidget(self.payment_combo, 1)
        vp_row.addWidget(self.bulky_check)

        wait_row = QHBoxLayout()
        self.wait_min_spin = QSpinBox()
        self.wait_min_spin.setRange(0, 600)
        self.wait_min_spin.setSuffix(" min")
        self.wait_min_spin.setValue(int(rd.wait_time_seconds) // 60)
        self.wait_sec_spin = QSpinBox()
        self.wait_sec_spin.setRange(0, 59)
        self.wait_sec_spin.setSuffix(" s")
        self.wait_sec_spin.setValue(int(rd.wait_time_seconds) % 60)
        wait_row.addWidget(self.wait_min_spin)
        wait_row.addWidget(self.wait_sec_spin)
        wait_row.addStretch(1)

        self.clock_price_spin = QDoubleSpinBox()
        self.clock_price_spin.setRange(0.0, 99999.99)
        self.clock_price_spin.setDecimals(2)
        self.clock_price_spin.setSuffix(" €")
        self.clock_price_spin.setValue(float(rd.clock_price))

        self.paid_price_spin = QDoubleSpinBox()
        self.paid_price_spin.setRange(0.0, 99999.99)
        self.paid_price_spin.setDecimals(2)
        self.paid_price_spin.setSuffix(" €")
        self.paid_price_spin.setValue(float(rd.paid_price))

        self.deposit_spin = QDoubleSpinBox()
        self.deposit_spin.setRange(0.0, 99999.99)
        self.deposit_spin.setDecimals(2)
        self.deposit_spin.setSuffix(" €")
        self.deposit_spin.setValue(float(rd.deposit))

        rform.addRow(t("preorders.dlg.passenger"), self.passenger_edit)
        rform.addRow(t("preorders.dlg.payer"), self.payer_edit)
        rform.addRow(t("preorders.dlg.start"), start_row)
        rform.addRow(t("preorders.dlg.dest"), dest_row)
        rform.addRow(t("preorders.dlg.veh_pay"), vp_row)
        rform.addRow(t("shifts.dlg.wait_min"), wait_row)
        rform.addRow(t("shifts.dlg.clock_price"), self.clock_price_spin)
        rform.addRow(t("shifts.dlg.paid_price"), self.paid_price_spin)
        rform.addRow(t("shifts.dlg.deposit"), self.deposit_spin)
        ride_lay.addLayout(rform)

        # Customer Wait Stops sub-table
        self._wait_stops: list[WaitStop] = [
            WaitStop(
                start_time=ws.start_time,
                end_time=ws.end_time,
                location=ws.location,
                lat=ws.lat,
                lng=ws.lng,
            )
            for ws in rd.wait_stops
        ]
        ws_hdr_row = QHBoxLayout()
        ws_hdr_row.addWidget(QLabel(f"<b>{t('shifts.dlg.wait_stops')}</b>"))
        ws_hdr_row.addStretch(1)
        self.add_ws_btn = QPushButton(t("shifts.dlg.ws_add"))
        self.add_ws_btn.clicked.connect(self._add_wait_stop)
        self.edit_ws_btn = QPushButton(t("common.edit"))
        self.edit_ws_btn.setEnabled(False)
        self.edit_ws_btn.clicked.connect(self._edit_wait_stop)
        self.del_ws_btn = QPushButton(t("common.remove"))
        self.del_ws_btn.setEnabled(False)
        self.del_ws_btn.clicked.connect(self._remove_wait_stop)
        ws_hdr_row.addWidget(self.add_ws_btn)
        ws_hdr_row.addWidget(self.edit_ws_btn)
        ws_hdr_row.addWidget(self.del_ws_btn)
        ride_lay.addLayout(ws_hdr_row)

        self.wait_stops_table = QTableWidget(0, 4)
        self.wait_stops_table.setHorizontalHeaderLabels(
            [
                t("shifts.dlg.ws_col_start"),
                t("shifts.dlg.ws_col_end"),
                t("shifts.dlg.ws_col_dur"),
                t("shifts.dlg.ws_col_loc"),
            ]
        )
        self.wait_stops_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.wait_stops_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.wait_stops_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.wait_stops_table.verticalHeader().setVisible(False)
        self.wait_stops_table.setMaximumHeight(110)
        ws_hdr = self.wait_stops_table.horizontalHeader()
        ws_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ws_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ws_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ws_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.wait_stops_table.itemSelectionChanged.connect(self._update_ws_buttons)
        self.wait_stops_table.cellDoubleClicked.connect(lambda _r, _c: self._edit_wait_stop())
        ride_lay.addWidget(self.wait_stops_table)
        self._refresh_wait_stops_table()

        layout.addWidget(self.ride_group)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._on_type_changed()
        self._on_payment_changed()

    def _maybe_fill_passenger(self, contact: Address) -> None:
        if not self.passenger_edit.text().strip() and contact.display_name != "(Unnamed)":
            self.passenger_edit.setText(contact.display_name)

    def _on_type_changed(self) -> None:
        is_taxi = str(self.type_combo.currentData() or "TAXI") == "TAXI"
        self.ride_group.setVisible(is_taxi)

    def _on_payment_changed(self) -> None:
        is_invoice = str(self.payment_combo.currentData() or "Cash") == "Invoice"
        if is_invoice:
            self.paid_price_spin.setValue(0.0)
            self.paid_price_spin.setEnabled(False)
            self.paid_price_spin.setToolTip(t("shifts.dlg.invoice_paid_tip"))
        else:
            self.paid_price_spin.setEnabled(True)
            self.paid_price_spin.setToolTip("")

    def _apply_template(self) -> None:
        if self.tpl_combo is None:
            return
        tpl_uuid = self.tpl_combo.currentData()
        tpl = next((x for x in self._templates if x.uuid == tpl_uuid), None)
        if not tpl:
            return
        if tpl.passenger:
            self.passenger_edit.setText(tpl.passenger)
        if tpl.payer:
            self.payer_edit.setText(tpl.payer)
        if tpl.start_address:
            self.start_addr_edit.setText(tpl.start_address)
        if tpl.destination_address:
            self.dest_addr_edit.setText(tpl.destination_address)
        idx = self.payment_combo.findData(tpl.type_payment)
        if idx >= 0:
            self.payment_combo.setCurrentIndex(idx)

    def _pick_contact(self, target: QLineEdit, fill_passenger: bool = True) -> None:
        contact = pick_contact_dialog(
            self._contacts,
            parent=self,
            initial_query=target.text(),
        )
        if contact is None:
            return
        if contact.formatted_address:
            target.setText(contact.formatted_address)
        if fill_passenger:
            self._maybe_fill_passenger(contact)

    def _refresh_wait_stops_table(self) -> None:
        self._wait_stops.sort(key=lambda w: w.start_time)
        self.wait_stops_table.setRowCount(len(self._wait_stops))
        for r, ws in enumerate(self._wait_stops):
            end_ms = ws.end_time if ws.end_time is not None else ws.start_time
            dur_txt = format_duration(ws.duration_ms(end_ms))
            vals = (
                _fmt_time(ws.start_time),
                _fmt_time(ws.end_time) if ws.end_time is not None else "—",
                dur_txt,
                ws.location.strip() or "—",
            )
            for c, txt in enumerate(vals):
                self.wait_stops_table.setItem(r, c, QTableWidgetItem(txt))
        self._update_ws_buttons()
        self.wait_stops_table.viewport().update()
        QTimer.singleShot(0, self.wait_stops_table.viewport().update)

    def _update_ws_buttons(self) -> None:
        has_sel = self.wait_stops_table.currentRow() >= 0 and len(self._wait_stops) > 0
        self.edit_ws_btn.setEnabled(has_sel)
        self.del_ws_btn.setEnabled(has_sel)

    def _add_wait_stop(self) -> None:
        qd = self.date_edit.date()
        st = self.start_picker.time()
        default_ms = int(datetime(qd.year(), qd.month(), qd.day(), st.hour(), st.minute()).timestamp() * 1000)
        dlg = WaitStopDialog(qd, default_ms, contacts=self._contacts, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._wait_stops.append(dlg.build_wait_stop())
            self._refresh_wait_stops_table()

    def _edit_wait_stop(self) -> None:
        row = self.wait_stops_table.currentRow()
        if row < 0 or row >= len(self._wait_stops):
            return
        qd = self.date_edit.date()
        ws = self._wait_stops[row]
        dlg = WaitStopDialog(qd, ws.start_time, wait_stop=ws, contacts=self._contacts, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._wait_stops[row] = dlg.build_wait_stop()
            self._refresh_wait_stops_table()

    def _remove_wait_stop(self) -> None:
        row = self.wait_stops_table.currentRow()
        if row < 0 or row >= len(self._wait_stops):
            return
        del self._wait_stops[row]
        self._refresh_wait_stops_table()

    def build_event(self) -> ShiftEvent:
        qd = self.date_edit.date()
        st = self.start_picker.time()
        et = self.end_picker.time()
        start_dt = datetime(qd.year(), qd.month(), qd.day(), st.hour(), st.minute())
        end_dt = datetime(qd.year(), qd.month(), qd.day(), et.hour(), et.minute())
        start_ms = int(start_dt.timestamp() * 1000)
        end_ms = int(end_dt.timestamp() * 1000)
        if end_ms < start_ms:
            # Handle midnight rollover cleanly
            end_ms += 24 * 3600 * 1000

        ev_type = str(self.type_combo.currentData() or "TAXI")
        existing_rd = self._event.ride_data if self._event else None
        ride_data: RideData | None = None
        if ev_type == "TAXI":
            ride_data = RideData(
                payer=self.payer_edit.text().strip(),
                passenger=self.passenger_edit.text().strip(),
                start=self.start_addr_edit.text().strip(),
                destination=self.dest_addr_edit.text().strip(),
                wait_time_seconds=self.wait_min_spin.value() * 60 + self.wait_sec_spin.value(),
                type_vehicle=str(self.vehicle_combo.currentData() or "Taxi"),
                type_payment=str(self.payment_combo.currentData() or "Cash"),
                is_bulky=self.bulky_check.isChecked(),
                clock_price=self.clock_price_spin.value(),
                paid_price=self.paid_price_spin.value(),
                deposit=self.deposit_spin.value(),
                start_lat=existing_rd.start_lat if existing_rd else None,
                start_lng=existing_rd.start_lng if existing_rd else None,
                end_lat=existing_rd.end_lat if existing_rd else None,
                end_lng=existing_rd.end_lng if existing_rd else None,
                wait_stops=list(self._wait_stops),
            )

        base = self._event or ShiftEvent(shift_uuid=self._shift.uuid)
        return ShiftEvent(
            uuid=base.uuid,
            shift_uuid=self._shift.uuid,
            type=ev_type,
            start_time=start_ms,
            end_time=end_ms,
            distance_meters=round(self.dist_spin.value() * 1000.0, 2),
            note=self.note_edit.text().strip(),
            ride_data=ride_data,
            updated_at=base.updated_at,
            deleted_at=None,
        )


# ======================================================================
# Split Shift Dialog (for forgotten End-Shift spanning multiple days)
# ======================================================================
def suggest_split_index(events: list[ShiftEvent]) -> int:
    """Suggest the most natural index where Shift 2 starts (date jump / largest gap)."""
    if len(events) < 2:
        return 0
    date_change_candidates: list[tuple[int, int]] = []
    best_gap_idx = 1
    best_gap_ms = -1
    for i in range(1, len(events)):
        prev_ev = events[i - 1]
        cur_ev = events[i]
        gap_ms = cur_ev.start_time - prev_ev.end_time
        if gap_ms > best_gap_ms:
            best_gap_ms = gap_ms
            best_gap_idx = i
        d_prev = datetime.fromtimestamp(prev_ev.start_time / 1000.0).date()
        d_cur = datetime.fromtimestamp(cur_ev.start_time / 1000.0).date()
        if d_cur > d_prev:
            date_change_candidates.append((gap_ms, i))

    if date_change_candidates:
        date_change_candidates.sort(key=lambda pair: (-pair[0], pair[1]))
        return date_change_candidates[0][1]
    return best_gap_idx


class SplitShiftDialog(QDialog):
    """Interactive dialog to split one overlong Shift into two logical shifts."""

    def __init__(self, shift: Shift, parent=None) -> None:
        super().__init__(parent)
        self._shift = shift
        self._events = sorted(
            [e for e in shift.events if e.deleted_at is None],
            key=lambda e: (e.start_time, e.uuid),
        )
        self._split_idx = max(1, suggest_split_index(self._events))

        self.setWindowTitle(t("shifts.split.title"))
        self.resize(720, 520)

        layout = QVBoxLayout(self)

        intro = QLabel(t("shifts.split.intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.events_table = QTableWidget(len(self._events), 5, self)
        self.events_table.setHorizontalHeaderLabels(
            [
                t("shifts.split.col_part"),
                t("shifts.split.col_date"),
                t("shifts.split.col_time"),
                t("shifts.split.col_type"),
                t("shifts.split.col_details"),
            ]
        )
        self.events_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.events_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.events_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events_table.setAlternatingRowColors(True)
        self.events_table.verticalHeader().setVisible(False)
        hdr = self.events_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)

        for r, ev in enumerate(self._events):
            dt_s = datetime.fromtimestamp(ev.start_time / 1000.0)
            date_txt = dt_s.strftime("%d.%m.%Y")
            time_txt = f"{_fmt_time(ev.start_time)}–{_fmt_time(ev.end_time)}"
            type_txt = label_event_type(ev.type)
            if ev.type == "TAXI" and ev.ride_data is not None:
                rd = ev.ride_data
                who = rd.passenger.strip() or t("shifts.ev.walkin")
                route = f"{rd.start.strip() or '—'} → {rd.destination.strip() or '—'}"
                detail_txt = f"{who}  ·  {route}"
            else:
                dur = format_duration(max(0, ev.end_time - ev.start_time))
                detail_txt = f"{dur}  {ev.note.strip()}".strip()

            self.events_table.setItem(r, 0, QTableWidgetItem(""))
            self.events_table.setItem(r, 1, QTableWidgetItem(date_txt))
            self.events_table.setItem(r, 2, QTableWidgetItem(time_txt))
            self.events_table.setItem(r, 3, QTableWidgetItem(type_txt))
            self.events_table.setItem(r, 4, QTableWidgetItem(detail_txt))

        self.events_table.cellClicked.connect(self._on_row_clicked)
        layout.addWidget(self.events_table, 1)

        # Editable Shift 1 End & Shift 2 Start boundary timestamps
        bounds_form = QFormLayout()

        s1_row = QHBoxLayout()
        self.s1_end_date = QDateEdit(self)
        self.s1_end_date.setCalendarPopup(True)
        self.s1_end_date.setDisplayFormat("dd.MM.yyyy")
        self.s1_end_time = TimePickerWidget(parent=self)
        self.s1_end_date.dateChanged.connect(self._update_summary_label)
        self.s1_end_time.timeChanged.connect(self._update_summary_label)
        s1_row.addWidget(self.s1_end_date)
        s1_row.addWidget(self.s1_end_time, 1)
        bounds_form.addRow(t("shifts.split.s1_end"), s1_row)

        s2_row = QHBoxLayout()
        self.s2_start_date = QDateEdit(self)
        self.s2_start_date.setCalendarPopup(True)
        self.s2_start_date.setDisplayFormat("dd.MM.yyyy")
        self.s2_start_time = TimePickerWidget(parent=self)
        self.s2_start_date.dateChanged.connect(self._update_summary_label)
        self.s2_start_time.timeChanged.connect(self._update_summary_label)
        s2_row.addWidget(self.s2_start_date)
        s2_row.addWidget(self.s2_start_time, 1)
        bounds_form.addRow(t("shifts.split.s2_start"), s2_row)

        layout.addLayout(bounds_form)

        self.summary_label = QLabel("", self)
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(self.summary_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t("shifts.split.confirm_btn"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.set_split_index(self._split_idx)

    def _on_row_clicked(self, row: int, _col: int) -> None:
        if row <= 0:
            QMessageBox.information(self, t("shifts.split.title"), t("shifts.split.invalid_row"))
            self.events_table.selectRow(self._split_idx)
            return
        self.set_split_index(row)

    def set_split_index(self, idx: int) -> None:
        idx = max(1, min(len(self._events) - 1, idx))
        self._split_idx = idx
        self.events_table.selectRow(idx)

        for r in range(len(self._events)):
            is_part2 = r >= idx
            item = self.events_table.item(r, 0)
            if item is not None:
                item.setText(t("shifts.split.part2") if is_part2 else t("shifts.split.part1"))
                fnt = item.font()
                fnt.setBold(is_part2)
                item.setFont(fnt)

        last_s1 = self._events[idx - 1]
        first_s2 = self._events[idx]
        dt1 = datetime.fromtimestamp(last_s1.end_time / 1000.0)
        dt2 = datetime.fromtimestamp(first_s2.start_time / 1000.0)

        self.s1_end_date.blockSignals(True)
        self.s1_end_date.setDate(QDate(dt1.year, dt1.month, dt1.day))
        self.s1_end_date.blockSignals(False)
        self.s1_end_time.setTime(QTime(dt1.hour, dt1.minute))

        self.s2_start_date.blockSignals(True)
        self.s2_start_date.setDate(QDate(dt2.year, dt2.month, dt2.day))
        self.s2_start_date.blockSignals(False)
        self.s2_start_time.setTime(QTime(dt2.hour, dt2.minute))

        self._update_summary_label()
        self.events_table.viewport().update()
        QTimer.singleShot(0, self.events_table.viewport().update)

    def _update_summary_label(self) -> None:
        s1_start_s = datetime.fromtimestamp(self._shift.start_time / 1000.0).strftime("%d.%m. %H:%M")
        s1_end_s = datetime.fromtimestamp(self.shift1_end_ms() / 1000.0).strftime("%d.%m. %H:%M")
        s2_start_s = datetime.fromtimestamp(self.shift2_start_ms() / 1000.0).strftime("%d.%m. %H:%M")
        s2_end_s = (
            datetime.fromtimestamp(self._shift.end_time / 1000.0).strftime("%d.%m. %H:%M")
            if self._shift.end_time
            else "—"
        )
        n1 = self._split_idx
        n2 = len(self._events) - self._split_idx
        self.summary_label.setText(
            t(
                "shifts.split.summary",
                s1_start=s1_start_s,
                s1_end=s1_end_s,
                n1=n1,
                s2_start=s2_start_s,
                s2_end=s2_end_s,
                n2=n2,
            )
        )

    def split_event_uuid(self) -> str:
        return self._events[self._split_idx].uuid

    def shift1_end_ms(self) -> int:
        qd = self.s1_end_date.date()
        qt = self.s1_end_time.time()
        return int(datetime(qd.year(), qd.month(), qd.day(), qt.hour(), qt.minute()).timestamp() * 1000)

    def shift2_start_ms(self) -> int:
        qd = self.s2_start_date.date()
        qt = self.s2_start_time.time()
        return int(datetime(qd.year(), qd.month(), qd.day(), qt.hour(), qt.minute()).timestamp() * 1000)


# ======================================================================
# Main Split-Pane Shifts View
# ======================================================================
class ShiftsView(QWidget):
    """Split-pane Shifts viewer & editor scoped per driver (or all drivers for Admin)."""

    def __init__(
        self,
        db: TdaDatabase,
        current_user: UserAccount,
        parent=None,
        *,
        config_path: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.current_user = current_user
        self._config_path = config_path
        self._shifts: list[Shift] = []

        layout = QVBoxLayout(self)

        # Top Filter & Shift Lifecycle Bar
        bar = QHBoxLayout()

        self.month_combo = QComboBox()
        self.month_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.month_combo)

        self.status_combo = QComboBox()
        self.status_combo.addItem(t("shifts.all_statuses"), None)
        for st in ("IMPORTED", "REVIEWED", "FINALIZED"):
            self.status_combo.addItem(label_shift_status(st), st)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.status_combo)

        self.show_disq_check = QCheckBox(t("shifts.show_disqualified"))
        self.show_disq_check.setChecked(False)
        self.show_disq_check.toggled.connect(self.refresh)
        bar.addWidget(self.show_disq_check)

        self.emp_filter: QComboBox | None = None
        if self.current_user.is_admin:
            self.emp_filter = QComboBox()
            self._populate_admin_emp_filter()
            self.emp_filter.currentIndexChanged.connect(self.refresh)
            bar.addWidget(self.emp_filter)

        bar.addStretch(1)

        self.review_btn = QPushButton(t("shifts.mark_reviewed"))
        self.review_btn.setEnabled(False)
        self.review_btn.clicked.connect(lambda: self._set_selected_status("REVIEWED"))

        self.finalize_btn = QPushButton(t("shifts.mark_finalized"))
        self.finalize_btn.setEnabled(False)
        self.finalize_btn.clicked.connect(lambda: self._set_selected_status("FINALIZED"))

        self.sent_btn = QPushButton(t("shifts.sent_btn"))
        self.sent_btn.setEnabled(False)
        self.sent_btn.clicked.connect(self._mark_selected_sent)

        self.disqualify_btn = QPushButton(t("shifts.disqualify_btn"))
        self.disqualify_btn.setEnabled(False)
        self.disqualify_btn.clicked.connect(self._disqualify_selected)

        self.restore_btn = QPushButton(t("shifts.restore_btn"))
        self.restore_btn.setVisible(False)
        self.restore_btn.clicked.connect(self._restore_selected)

        self.export_pdf_btn = QPushButton(t("shifts.export_pdf_btn"))
        self.export_pdf_btn.setEnabled(False)
        self.export_pdf_btn.clicked.connect(self.export_selected_shift_pdf)

        self.count_label = QLabel(t("shifts.count_many", n=0))

        bar.addWidget(self.export_pdf_btn)
        bar.addWidget(self.review_btn)
        bar.addWidget(self.finalize_btn)
        bar.addWidget(self.sent_btn)
        bar.addWidget(self.disqualify_btn)
        bar.addWidget(self.restore_btn)
        bar.addWidget(self.count_label)
        layout.addLayout(bar)

        # Split Pane
        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        # Left table
        self.shifts_table = QTableWidget(0, 6)
        self.shifts_table.setHorizontalHeaderLabels(
            [
                t("shifts.col.date"),
                t("shifts.col.time"),
                t("shifts.col.duration"),
                t("shifts.col.rides"),
                t("shifts.col.paid"),
                t("shifts.col.status"),
            ]
        )
        self.shifts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.shifts_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.shifts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.shifts_table.setAlternatingRowColors(True)
        self.shifts_table.verticalHeader().setVisible(False)
        sh_hdr = self.shifts_table.horizontalHeader()
        sh_hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        sh_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.shifts_table.itemSelectionChanged.connect(self._on_selection_changed)
        splitter.addWidget(self.shifts_table)

        # Right detail inspector & editor
        detail_widget = QWidget(self)
        detail_layout = QVBoxLayout(detail_widget)
        detail_layout.setContentsMargins(6, 0, 0, 0)

        hdr_row = QHBoxLayout()
        self.header_label = QLabel(t("shifts.empty_selection"))
        self.header_label.setWordWrap(True)
        self.edit_shift_btn = QPushButton(t("shifts.edit_shift_btn"))
        self.edit_shift_btn.setEnabled(False)
        self.edit_shift_btn.clicked.connect(self.edit_selected_shift)
        self.split_shift_btn = QPushButton(t("shifts.split_btn"))
        self.split_shift_btn.setEnabled(False)
        self.split_shift_btn.clicked.connect(self.split_selected_shift)
        self.reset_raw_btn = QPushButton(t("shifts.reset_raw_btn"))
        self.reset_raw_btn.setEnabled(False)
        self.reset_raw_btn.clicked.connect(self._reset_selected_from_raw)
        hdr_row.addWidget(self.header_label, 1)
        hdr_row.addWidget(self.edit_shift_btn)
        hdr_row.addWidget(self.split_shift_btn)
        hdr_row.addWidget(self.reset_raw_btn)
        detail_layout.addLayout(hdr_row)

        # Lock / Disqualified banner
        self.state_banner = QFrame(self)
        self.state_banner.setFrameShape(QFrame.Shape.StyledPanel)
        st_lay = QVBoxLayout(self.state_banner)
        st_lay.setContentsMargins(8, 6, 8, 6)
        self.state_banner_label = QLabel("")
        self.state_banner_label.setWordWrap(True)
        st_lay.addWidget(self.state_banner_label)
        self.state_banner.setVisible(False)
        detail_layout.addWidget(self.state_banner)

        # Sanity banner
        self.sanity_banner = QFrame(self)
        self.sanity_banner.setFrameShape(QFrame.Shape.StyledPanel)
        banner_lay = QVBoxLayout(self.sanity_banner)
        banner_lay.setContentsMargins(8, 6, 8, 6)
        self.sanity_label = QLabel("")
        self.sanity_label.setWordWrap(True)
        banner_lay.addWidget(self.sanity_label)
        self.sanity_banner.setVisible(False)
        detail_layout.addWidget(self.sanity_banner)

        # Counters table
        detail_layout.addWidget(QLabel(f"<b>{t('shifts.detail.counters')}</b>"))
        self.counters_table = QTableWidget(3, 6)
        self.counters_table.setHorizontalHeaderLabels(
            [
                "",
                t("shifts.detail.col_veh"),
                t("shifts.detail.col_clk"),
                t("shifts.detail.col_used"),
                t("shifts.detail.col_rides"),
                t("shifts.detail.col_price"),
            ]
        )
        self.counters_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.counters_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.counters_table.verticalHeader().setVisible(False)
        self.counters_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.counters_table.setFixedHeight(124)
        detail_layout.addWidget(self.counters_table)

        self.times_label = QLabel("")
        self.times_label.setWordWrap(True)
        detail_layout.addWidget(self.times_label)

        self.revenue_label = QLabel("")
        self.revenue_label.setWordWrap(True)
        detail_layout.addWidget(self.revenue_label)

        # Events header + edit toolbar
        ev_bar = QHBoxLayout()
        ev_bar.addWidget(QLabel(f"<b>{t('shifts.detail.events')}</b>"))
        ev_bar.addStretch(1)
        self.add_ev_btn = QPushButton(t("shifts.add_event_btn"))
        self.add_ev_btn.setEnabled(False)
        self.add_ev_btn.clicked.connect(self.add_event)
        self.edit_ev_btn = QPushButton(t("shifts.edit_event_btn"))
        self.edit_ev_btn.setEnabled(False)
        self.edit_ev_btn.clicked.connect(self.edit_selected_event)
        self.del_ev_btn = QPushButton(t("shifts.delete_event_btn"))
        self.del_ev_btn.setEnabled(False)
        self.del_ev_btn.clicked.connect(self.delete_selected_event)
        ev_bar.addWidget(self.add_ev_btn)
        ev_bar.addWidget(self.edit_ev_btn)
        ev_bar.addWidget(self.del_ev_btn)
        detail_layout.addLayout(ev_bar)

        self.events_table = QTableWidget(0, 8)
        self.events_table.setHorizontalHeaderLabels(
            [
                t("shifts.ev.time"),
                t("shifts.ev.type"),
                t("shifts.ev.customer"),
                t("shifts.ev.route"),
                t("shifts.ev.payment"),
                t("shifts.ev.clock"),
                t("shifts.ev.paid"),
                t("shifts.ev.notes"),
            ]
        )
        self.events_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.events_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.events_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events_table.setAlternatingRowColors(True)
        self.events_table.verticalHeader().setVisible(False)
        ev_hdr = self.events_table.horizontalHeader()
        ev_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ev_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ev_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        ev_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        ev_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        ev_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        ev_hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        ev_hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Interactive)
        self.events_table.itemSelectionChanged.connect(self._update_event_buttons)
        self.events_table.cellDoubleClicked.connect(lambda _r, _c: self.edit_selected_event())
        detail_layout.addWidget(self.events_table, 1)

        del_ev_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.events_table)
        del_ev_shortcut.activated.connect(self.delete_selected_event)

        splitter.addWidget(detail_widget)
        splitter.setSizes([380, 700])
        layout.addWidget(splitter, 1)

        self._populate_months()
        self.refresh()

    def _active_employee_uuid(self) -> str | None:
        if self.current_user.is_admin:
            chosen = self.emp_filter.currentData() if self.emp_filter else None
            return str(chosen) if chosen else None
        return self.current_user.employee_uuid

    def _populate_admin_emp_filter(self) -> None:
        if self.emp_filter is None:
            return
        cur = self.emp_filter.currentData()
        self.emp_filter.blockSignals(True)
        self.emp_filter.clear()
        self.emp_filter.addItem(t("common.all_drivers"), None)
        for emp in self.db.list_employees(include_inactive=True):
            self.emp_filter.addItem(emp.display_name, emp.uuid)
        idx = self.emp_filter.findData(cur)
        if idx >= 0:
            self.emp_filter.setCurrentIndex(idx)
        self.emp_filter.blockSignals(False)

    def _populate_months(self) -> None:
        cur = self.month_combo.currentData()
        self.month_combo.blockSignals(True)
        self.month_combo.clear()
        self.month_combo.addItem(t("shifts.all_months"), None)
        for yr, mo in self.db.list_shift_months(
            employee_uuid=self._active_employee_uuid(),
            include_disqualified=self.show_disq_check.isChecked(),
        ):
            self.month_combo.addItem(f"{mo:02d}/{yr}", (yr, mo))
        idx = self.month_combo.findData(cur)
        if idx >= 0:
            self.month_combo.setCurrentIndex(idx)
        self.month_combo.blockSignals(False)

    def refresh(self) -> None:
        if self.emp_filter is not None:
            self._populate_admin_emp_filter()
        self._populate_months()

        selected_uuid = self._selected_shift_uuid()
        ym = self.month_combo.currentData()
        year, month = ym if isinstance(ym, tuple) else (None, None)
        status = self.status_combo.currentData()
        show_disq = self.show_disq_check.isChecked()

        self._shifts = self.db.list_shifts(
            employee_uuid=self._active_employee_uuid(),
            status=str(status) if status else None,
            year=year,
            month=month,
            include_disqualified=show_disq,
            include_deleted=False,
            include_events=True,
        )

        self.shifts_table.setRowCount(len(self._shifts))
        reselect_row = 0 if self._shifts else -1
        for r, sh in enumerate(self._shifts):
            summary = calculate_shift_summary(sh)
            dt_start = datetime.fromtimestamp(sh.start_time / 1000.0)
            time_span = f"{dt_start.strftime('%H:%M')}–{_fmt_time(sh.end_time)}"
            status_txt = label_shift_status(sh.status)
            if sh.is_sent:
                status_txt = f"{t('shifts.sent_tag')} 🔒"
            vals = (
                dt_start.strftime("%d.%m.%Y"),
                time_span,
                format_duration(summary.total_duration_ms),
                str(summary.logged_taxi_count),
                _fmt_money(summary.sum_collected),
                status_txt,
            )
            for c, text in enumerate(vals):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, sh.uuid)
                self.shifts_table.setItem(r, c, it)
            if sh.uuid == selected_uuid:
                reselect_row = r

        count_txt = (
            t("shifts.count_one")
            if len(self._shifts) == 1
            else t("shifts.count_many", n=len(self._shifts))
        )
        self.count_label.setText(count_txt)

        if reselect_row >= 0:
            self.shifts_table.selectRow(reselect_row)
            self._render_shift_detail(self._shifts[reselect_row])
        else:
            self._clear_detail()

        self._flush_tables()

    def _flush_tables(self) -> None:
        self.shifts_table.viewport().update()
        self.events_table.viewport().update()
        QTimer.singleShot(0, self.shifts_table.viewport().update)
        QTimer.singleShot(0, self.events_table.viewport().update)

    def _selected_shift_uuid(self) -> str | None:
        rows = (
            self.shifts_table.selectionModel().selectedRows()
            if self.shifts_table.selectionModel()
            else []
        )
        if not rows:
            return None
        item = self.shifts_table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _selected_shift(self) -> Shift | None:
        uid = self._selected_shift_uuid()
        if not uid:
            return None
        return next((s for s in self._shifts if s.uuid == uid), None)

    def _selected_event_uuid(self) -> str | None:
        rows = (
            self.events_table.selectionModel().selectedRows()
            if self.events_table.selectionModel()
            else []
        )
        if not rows:
            return None
        item = self.events_table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _on_selection_changed(self) -> None:
        sh = self._selected_shift()
        if sh is None:
            self._clear_detail()
        else:
            self._render_shift_detail(sh)

    def _update_event_buttons(self) -> None:
        sh = self._selected_shift()
        mutable = sh is not None and not sh.is_sent and sh.status != "DISQUALIFIED"
        has_ev = self._selected_event_uuid() is not None
        self.add_ev_btn.setEnabled(mutable)
        self.edit_ev_btn.setEnabled(mutable and has_ev)
        self.del_ev_btn.setEnabled(mutable and has_ev)

    def _clear_detail(self) -> None:
        self.header_label.setText(t("shifts.empty_selection"))
        self.state_banner.setVisible(False)
        self.sanity_banner.setVisible(False)
        self.times_label.setText("")
        self.revenue_label.setText("")
        for r in range(3):
            for c in range(6):
                self.counters_table.setItem(r, c, QTableWidgetItem(""))
        self.events_table.setRowCount(0)
        self.export_pdf_btn.setEnabled(False)
        self.review_btn.setEnabled(False)
        self.finalize_btn.setEnabled(False)
        self.sent_btn.setEnabled(False)
        self.disqualify_btn.setEnabled(False)
        self.restore_btn.setVisible(False)
        self.edit_shift_btn.setEnabled(False)
        self.split_shift_btn.setEnabled(False)
        self.reset_raw_btn.setEnabled(False)
        self._update_event_buttons()

    def _render_shift_detail(self, shift: Shift) -> None:
        summary = calculate_shift_summary(shift)
        dt = datetime.fromtimestamp(shift.start_time / 1000.0)
        driver_txt = " ".join(p for p in (shift.driver_id, shift.driver_name) if p).strip() or "—"
        self.header_label.setText(
            t(
                "shifts.detail.header",
                date=f"{dt.strftime('%d.%m.%Y')} ({dt.strftime('%H:%M')}–{_fmt_time(shift.end_time)})",
                company=shift.company_name or "—",
                driver=driver_txt,
                vehicle=shift.vehicle_number or "—",
            )
        )

        # Lock / Disqualified state banner
        if shift.is_sent:
            self.state_banner.setVisible(True)
            self.state_banner.setStyleSheet(
                "QFrame { border: 1.5px solid #3a7bd5; border-radius: 4px; }"
            )
            self.state_banner_label.setText(
                f"🔒 {t('shifts.sent_banner', when=_fmt_dt(shift.sent_at))}"
            )
        elif shift.status == "DISQUALIFIED":
            self.state_banner.setVisible(True)
            self.state_banner.setStyleSheet(
                "QFrame { border: 1.5px solid #d9534f; border-radius: 4px; }"
            )
            self.state_banner_label.setText(
                t(
                    "shifts.disqualified_banner",
                    when=_fmt_dt(shift.disqualified_at),
                    reason=shift.disqualified_reason or "—",
                )
            )
        else:
            self.state_banner.setVisible(False)

        # Sanity banner
        self.sanity_banner.setVisible(True)
        if not summary.warnings:
            self.sanity_banner.setStyleSheet(
                "QFrame { border: 1px solid #2e9f63; border-radius: 4px; }"
            )
            self.sanity_label.setText(t("shifts.sanity.ok"))
        else:
            self.sanity_banner.setStyleSheet(
                "QFrame { border: 1px solid #e09f3e; border-radius: 4px; }"
            )
            lines = [f"• {_translate_warning(w)}" for w in summary.warnings]
            self.sanity_label.setText("\n".join(lines))

        # Counters table
        rows_data = [
            (
                t("shifts.detail.row_start"),
                _fmt_km(shift.vehicle_counter_start),
                _fmt_km(shift.clock_counter_start),
                _fmt_km(shift.clock_counter_used_start),
                str(shift.rides_counter_start),
                _fmt_money(shift.price_counter_start),
            ),
            (
                t("shifts.detail.row_end"),
                _fmt_km(shift.vehicle_counter_end),
                _fmt_km(shift.clock_counter_end),
                _fmt_km(shift.clock_counter_used_end),
                str(shift.rides_counter_end),
                _fmt_money(shift.price_counter_end),
            ),
            (
                t("shifts.detail.row_total"),
                _fmt_km(summary.vehicle_km),
                _fmt_km(summary.clock_km),
                _fmt_km(summary.clock_used_km),
                str(summary.rides_counter_diff),
                _fmt_money(summary.price_counter_diff),
            ),
        ]
        for r, row_vals in enumerate(rows_data):
            for c, txt in enumerate(row_vals):
                it = QTableWidgetItem(txt)
                if c > 0:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.counters_table.setItem(r, c, it)

        self.times_label.setText(
            t(
                "shifts.detail.times",
                total=format_duration(summary.total_duration_ms),
                brk=format_duration(summary.break_ms),
                rdy=format_duration(summary.readiness_ms),
                wage=format_duration(summary.wage_hours_ms),
            )
        )
        self.revenue_label.setText(
            t(
                "shifts.detail.revenue",
                cash=_fmt_money(summary.sum_cash_paid),
                fixed=_fmt_money(summary.sum_fixed_paid),
                dep=_fmt_money(summary.sum_deposit),
                collected=_fmt_money(summary.sum_collected),
                inv_worth=_fmt_money(summary.sum_invoice_worth),
            )
        )

        # Chronological events table
        active_events = [e for e in shift.events if e.deleted_at is None]
        self.events_table.setRowCount(len(active_events))
        for r, ev in enumerate(active_events):
            time_txt = f"{_fmt_time(ev.start_time)}–{_fmt_time(ev.end_time)}"
            type_txt = label_event_type(ev.type)
            if ev.type == "TAXI" and ev.ride_data is not None:
                rd = ev.ride_data
                cust = rd.passenger.strip() or t("shifts.ev.walkin")
                if rd.payer.strip():
                    cust = f"{cust}, {rd.payer.strip()}"
                route = f"{rd.start.strip() or '—'} → {rd.destination.strip() or '—'}"
                pay_txt = label_payment(rd.type_payment)
                clock_txt = _fmt_money(rd.clock_price)
                paid_txt = "—" if rd.type_payment == "Invoice" else _fmt_money(rd.paid_price)
                note_parts = []
                if rd.deposit > 0:
                    note_parts.append(t("shifts.ev.deposit_fmt", amount=_fmt_money(rd.deposit)))
                for ws in rd.wait_stops:
                    ws_end = ws.end_time if ws.end_time is not None else ev.end_time
                    ws_txt = t(
                        "shifts.ev.wait_stop_fmt",
                        start=_fmt_time(ws.start_time),
                        end=_fmt_time(ws_end),
                        dur=format_duration(ws.duration_ms(ws_end)),
                    )
                    if ws.location.strip():
                        ws_txt = f"{ws_txt} ({ws.location.strip()})"
                    note_parts.append(ws_txt)
                if rd.wait_time_seconds > 0 and not rd.wait_stops:
                    note_parts.append(
                        t("shifts.ev.wait_fmt", dur=format_duration(rd.wait_time_seconds * 1000))
                    )
                if ev.note.strip() and ev.note.strip() != rd.passenger.strip():
                    note_parts.append(ev.note.strip())
                note_txt = " · ".join(note_parts)
            else:
                cust = "—"
                route = format_duration(max(0, ev.end_time - ev.start_time))
                pay_txt = "—"
                clock_txt = "—"
                paid_txt = "—"
                note_txt = ev.note.strip()

            vals = (time_txt, type_txt, cust, route, pay_txt, clock_txt, paid_txt, note_txt)
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, ev.uuid)
                if c in (5, 6):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.events_table.setItem(r, c, it)

        # Button enablement strictly honoring `is_sent` & `DISQUALIFIED`
        is_disq = shift.status == "DISQUALIFIED"
        mutable = not shift.is_sent and not is_disq

        self.export_pdf_btn.setEnabled(True)
        self.review_btn.setEnabled(mutable and shift.status == "IMPORTED")
        self.finalize_btn.setEnabled(mutable and shift.status in ("IMPORTED", "REVIEWED"))
        self.sent_btn.setEnabled(mutable)
        self.disqualify_btn.setVisible(not is_disq)
        self.disqualify_btn.setEnabled(mutable)
        self.restore_btn.setVisible(is_disq and not shift.is_sent)
        self.restore_btn.setEnabled(is_disq and not shift.is_sent)
        self.edit_shift_btn.setEnabled(mutable)
        self.split_shift_btn.setEnabled(mutable and len(active_events) >= 2)
        self.reset_raw_btn.setEnabled(not shift.is_sent and bool(shift.raw_json))
        self._update_event_buttons()
        self._flush_tables()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def export_selected_shift_pdf(self) -> None:
        sh = self._selected_shift()
        if not sh:
            return
        dt = datetime.fromtimestamp(sh.start_time / 1000.0)
        cfg = load_config(self._config_path)
        default_dir = resolve_pdf_output_dir(cfg.pdf_output_dir)
        default_name = f"Schichtabrechnung_{dt.strftime('%Y-%m-%d_%H%M')}.pdf"

        chosen_path, _ = QFileDialog.getSaveFileName(
            self,
            t("shifts.pdf.save_title"),
            str(default_dir / default_name),
            t("preorders.pdf.filter"),
        )
        if not chosen_path:
            return
        if not chosen_path.lower().endswith(".pdf"):
            chosen_path += ".pdf"

        try:
            out_path = export_shift_report_pdf(Path(chosen_path), sh)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, t("preorders.pdf.failed_title"), str(exc))
            return

        answer = QMessageBox.question(
            self,
            t("shifts.pdf.done_title"),
            t("shifts.pdf.done_msg", path=out_path),
        )
        if answer == QMessageBox.StandardButton.Yes:
            cfg = load_config(self._config_path)
            ok, err = open_pdf_file(out_path, cfg.pdf_viewer)
            if not ok:
                QMessageBox.warning(
                    self,
                    t("pdf.open_failed_title"),
                    t("pdf.open_failed_msg", err=err),
                )

    def _set_selected_status(self, new_status: str) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent:
            return
        try:
            self.db.set_shift_status(sh.uuid, new_status)
        except ValueError as exc:
            QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
            return
        self.refresh()

    def _disqualify_selected(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent:
            return
        date_str = _fmt_dt(sh.start_time)
        reason, ok = QInputDialog.getText(
            self,
            t("shifts.disqualify_title"),
            t("shifts.disqualify_prompt", date=date_str),
        )
        if not ok:
            return
        if not reason.strip():
            QMessageBox.warning(
                self, t("shifts.disqualify_title"), t("shifts.disqualify_reason_required")
            )
            return
        try:
            self.db.disqualify_shift(sh.uuid, reason.strip())
        except ValueError as exc:
            QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
            return
        self.refresh()

    def _restore_selected(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent or sh.status != "DISQUALIFIED":
            return
        try:
            self.db.restore_disqualified_shift(sh.uuid)
        except ValueError as exc:
            QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
            return
        self.refresh()

    def _mark_selected_sent(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent or sh.status == "DISQUALIFIED":
            return
        date_str = _fmt_dt(sh.start_time)
        answer = QMessageBox.question(
            self,
            t("shifts.sent_confirm_title"),
            t("shifts.sent_confirm_msg", date=date_str),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.mark_shift_sent(sh.uuid)
        except ValueError as exc:
            QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
            return
        self.refresh()

    def edit_selected_shift(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent or sh.status == "DISQUALIFIED":
            return
        dlg = EditShiftDialog(sh, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self.db.update_shift_details(dlg.build_updated_shift())
            except ValueError as exc:
                QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
                return
            self.refresh()

    def split_selected_shift(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent or sh.status == "DISQUALIFIED":
            return
        active = [e for e in sh.events if e.deleted_at is None]
        if len(active) < 2:
            return
        dlg = SplitShiftDialog(sh, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                s1, s2 = self.db.split_shift(
                    sh.uuid,
                    split_event_uuid=dlg.split_event_uuid(),
                    shift1_end_time=dlg.shift1_end_ms(),
                    shift2_start_time=dlg.shift2_start_ms(),
                )
            except ValueError as exc:
                QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
                return
            self._populate_months()
            self.refresh()
            QMessageBox.information(
                self,
                t("shifts.split.done_title"),
                t("shifts.split.done_msg", n1=len(s1.events), n2=len(s2.events)),
            )

    def add_event(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent or sh.status == "DISQUALIFIED":
            return
        dlg = ShiftEventDialog(
            shift=sh,
            contacts=self.db.list_addresses(include_deleted=False),
            templates=self.db.list_ride_templates(include_deleted=False),
            event=None,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self.db.save_shift_event(sh.uuid, dlg.build_event())
            except ValueError as exc:
                QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
                return
            self.refresh()

    def edit_selected_event(self) -> None:
        sh = self._selected_shift()
        ev_uuid = self._selected_event_uuid()
        if not sh or not ev_uuid or sh.is_sent or sh.status == "DISQUALIFIED":
            return
        ev = next((e for e in sh.events if e.uuid == ev_uuid), None)
        if ev is None:
            return
        dlg = ShiftEventDialog(
            shift=sh,
            contacts=self.db.list_addresses(include_deleted=False),
            templates=self.db.list_ride_templates(include_deleted=False),
            event=ev,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                self.db.save_shift_event(sh.uuid, dlg.build_event())
            except ValueError as exc:
                QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
                return
            self.refresh()

    def delete_selected_event(self) -> None:
        sh = self._selected_shift()
        ev_uuid = self._selected_event_uuid()
        if not sh or not ev_uuid or sh.is_sent or sh.status == "DISQUALIFIED":
            return
        ev = next((e for e in sh.events if e.uuid == ev_uuid), None)
        if ev is None:
            return
        label = label_event_type(ev.type)
        if ev.ride_data and ev.ride_data.passenger:
            label = f"{label} — {ev.ride_data.passenger}"
        answer = QMessageBox.question(
            self,
            t("shifts.del_event_title"),
            t("shifts.del_event_msg", label=label),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.soft_delete_shift_event(sh.uuid, ev_uuid)
        except ValueError as exc:
            QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
            return
        self.refresh()

    def _reset_selected_from_raw(self) -> None:
        sh = self._selected_shift()
        if not sh or sh.is_sent or not sh.raw_json:
            return
        answer = QMessageBox.question(
            self,
            t("shifts.reset_confirm_title"),
            t("shifts.reset_confirm_msg"),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.reset_shift_from_raw(sh.uuid)
        except ValueError as exc:
            QMessageBox.warning(self, t("shifts.locked_error_title"), str(exc))
            return
        self.refresh()
