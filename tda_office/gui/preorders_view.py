"""Pre-Orders (Vorbestellungen) management view, edit dialog, and A4 PDF export."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, QEvent, QObject, Qt, QTime, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCalendarWidget,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.config import load_config, open_pdf_file, resolve_pdf_output_dir
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import (
    label_payment,
    label_preorder_status,
    label_vehicle,
    t,
)
from tda_office.core.models import (
    VALID_PAYMENT_TYPES,
    VALID_PREORDER_STATUSES,
    VALID_VEHICLE_TYPES,
    Address,
    Employee,
    PreOrder,
    RideTemplate,
    UserAccount,
)
from tda_office.core.preorders_pdf import export_preorders_pdf
from tda_office.gui.address_picker import (
    attach_address_completer,
    attach_passenger_completer,
    pick_contact_dialog,
)
from tda_office.gui.time_picker import TimePickerWidget


def _date_to_range_ms(start_d: date, end_d: date) -> tuple[int, int]:
    """Convert inclusive local [start_d, end_d] dates to epoch ms bounds."""
    start_dt = datetime.combine(start_d, time.min)
    end_dt = datetime.combine(end_d, time(23, 59, 59, 999000))
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


class NullableDateEdit(QWidget):
    """Date picker that can start completely empty (unset) and opens a clean Calendar dialog."""

    dateChanged = Signal(QDate)  # noqa: N815

    def __init__(self, initial: QDate | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._date: QDate = QDate()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.display_edit = QLineEdit(self)
        self.display_edit.setReadOnly(True)
        self.display_edit.setPlaceholderText(t("preorders.dlg.date_ph"))
        self.display_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.display_edit.installEventFilter(self)

        self.cal_btn = QPushButton(t("preorders.dlg.pick_date_btn"), self)
        self.cal_btn.clicked.connect(self.open_calendar)

        layout.addWidget(self.display_edit, 1)
        layout.addWidget(self.cal_btn)

        if initial is not None and initial.isValid():
            self.setDate(initial)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.display_edit and event.type() == QEvent.Type.MouseButtonRelease:
            self.open_calendar()
            return True
        return super().eventFilter(obj, event)

    def has_date(self) -> bool:
        return self._date.isValid()

    def date(self) -> QDate:
        return QDate(self._date)

    def setDate(self, qdate: QDate) -> None:  # noqa: N802
        if qdate.isValid():
            self._date = QDate(qdate)
            self.display_edit.setText(self._date.toString("dd.MM.yyyy"))
        else:
            self._date = QDate()
            self.display_edit.clear()
        self.dateChanged.emit(self.date())

    def open_calendar(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(t("preorders.dlg.date_dlg_title"))
        dlg.setModal(True)
        lay = QVBoxLayout(dlg)

        cal = QCalendarWidget(dlg)
        cal.setGridVisible(True)
        cal.setSelectedDate(self._date if self._date.isValid() else QDate.currentDate())
        cal.clicked.connect(lambda qd: (self.setDate(qd), dlg.accept()))
        lay.addWidget(cal)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dlg
        )
        btns.button(QDialogButtonBox.StandardButton.Ok).setText(t("common.apply"))
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        btns.accepted.connect(lambda: (self.setDate(cal.selectedDate()), dlg.accept()))
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        dlg.exec()


class PreOrderDialog(QDialog):
    """Create or edit a scheduled Pre-Order with 1-click Ride Template & Contact fill."""

    def __init__(
        self,
        contacts: list[Address],
        templates: list[RideTemplate],
        employees: list[Employee],
        order: PreOrder | None = None,
        default_employee_uuid: str | None = None,
        lock_employee: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._contacts = contacts
        self._templates = templates
        self._order = order
        self.setWindowTitle(t("preorders.dlg.edit") if order else t("preorders.dlg.new"))
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)

        # Quick fill from Ride Template
        if templates:
            tpl_row = QHBoxLayout()
            tpl_row.addWidget(QLabel(t("preorders.dlg.fill_tpl")))
            self.tpl_combo = QComboBox()
            self.tpl_combo.addItem(t("preorders.dlg.select_tpl"), None)
            for tpl in templates:
                self.tpl_combo.addItem(tpl.template_name, tpl.uuid)
            apply_tpl_btn = QPushButton(t("common.apply"))
            apply_tpl_btn.clicked.connect(self._apply_selected_template)
            tpl_row.addWidget(self.tpl_combo, 1)
            tpl_row.addWidget(apply_tpl_btn)
            layout.addLayout(tpl_row)
        else:
            self.tpl_combo = None

        form = QFormLayout()

        # Pickup Date (starts unset on new pre-orders so driver picks explicitly) & TimePickerWidget
        if order is not None and order.pickup_time > 0:
            init_dt = datetime.fromtimestamp(order.pickup_time / 1000.0)
            init_qdate: QDate | None = QDate(init_dt.year, init_dt.month, init_dt.day)
            init_qtime: QTime | None = QTime(init_dt.hour, init_dt.minute)
        else:
            init_qdate = None
            init_qtime = None

        date_row = QHBoxLayout()
        self.date_edit = NullableDateEdit(initial=init_qdate, parent=self)

        today_btn = QPushButton(t("common.today"))
        today_btn.clicked.connect(lambda: self._set_pickup_day_offset(0))
        tmrw_btn = QPushButton(t("common.tomorrow"))
        tmrw_btn.clicked.connect(lambda: self._set_pickup_day_offset(1))

        date_row.addWidget(self.date_edit, 1)
        date_row.addWidget(today_btn)
        date_row.addWidget(tmrw_btn)
        form.addRow(t("preorders.dlg.pickup_date"), date_row)

        self.time_picker = TimePickerWidget(
            initial=init_qtime,
            parent=self,
            allow_empty=(order is None),
        )
        form.addRow(t("preorders.dlg.pickup_time"), self.time_picker)

        self.passenger_edit = QLineEdit(order.passenger if order else "")
        self.passenger_edit.setPlaceholderText(t("preorders.dlg.passenger_ph"))
        attach_passenger_completer(self.passenger_edit, contacts)
        form.addRow(t("preorders.dlg.passenger"), self.passenger_edit)

        self.phone_edit = QLineEdit(order.phone if order else "")
        self.phone_edit.setPlaceholderText(t("preorders.dlg.phone_ph"))
        form.addRow(t("preorders.dlg.phone"), self.phone_edit)

        self.payer_edit = QLineEdit(order.payer if order else "")
        self.payer_edit.setPlaceholderText(t("preorders.dlg.payer_ph"))
        form.addRow(t("preorders.dlg.payer"), self.payer_edit)

        start_row = QHBoxLayout()
        self.start_edit = QLineEdit(order.start_address if order else "")
        attach_address_completer(
            self.start_edit,
            contacts,
            on_contact_picked=self._maybe_fill_passenger,
        )
        pick_start_btn = QPushButton(t("common.pick"))
        pick_start_btn.clicked.connect(
            lambda: self._pick_contact_into(self.start_edit, fill_passenger=True)
        )
        start_row.addWidget(self.start_edit, 1)
        start_row.addWidget(pick_start_btn)
        form.addRow(t("preorders.dlg.start"), start_row)

        dest_row = QHBoxLayout()
        self.dest_edit = QLineEdit(order.destination_address if order else "")
        attach_address_completer(self.dest_edit, contacts)
        pick_dest_btn = QPushButton(t("common.pick"))
        pick_dest_btn.clicked.connect(
            lambda: self._pick_contact_into(self.dest_edit, fill_passenger=False)
        )
        dest_row.addWidget(self.dest_edit, 1)
        dest_row.addWidget(pick_dest_btn)
        form.addRow(t("preorders.dlg.dest"), dest_row)

        veh_pay_row = QHBoxLayout()
        self.vehicle_combo = QComboBox()
        for code in VALID_VEHICLE_TYPES:
            self.vehicle_combo.addItem(label_vehicle(code), code)
        if order:
            idx = self.vehicle_combo.findData(order.type_vehicle)
            if idx >= 0:
                self.vehicle_combo.setCurrentIndex(idx)

        self.payment_combo = QComboBox()
        for code in VALID_PAYMENT_TYPES:
            self.payment_combo.addItem(label_payment(code), code)
        if order:
            idx = self.payment_combo.findData(order.type_payment)
            if idx >= 0:
                self.payment_combo.setCurrentIndex(idx)

        self.bulky_check = QCheckBox(t("preorders.dlg.bulky"))
        self.bulky_check.setChecked(bool(order.is_bulky) if order else False)

        veh_pay_row.addWidget(self.vehicle_combo, 1)
        veh_pay_row.addWidget(self.payment_combo, 1)
        veh_pay_row.addWidget(self.bulky_check)
        form.addRow(t("preorders.dlg.veh_pay"), veh_pay_row)

        rem_status_row = QHBoxLayout()
        self.reminder_spin = QSpinBox()
        self.reminder_spin.setRange(0, 240)
        self.reminder_spin.setSingleStep(5)
        self.reminder_spin.setSuffix(t("preorders.dlg.min_before"))
        self.reminder_spin.setValue(int(order.reminder_minutes) if order else 15)

        self.status_combo = QComboBox()
        for code in VALID_PREORDER_STATUSES:
            self.status_combo.addItem(label_preorder_status(code), code)
        if order:
            idx = self.status_combo.findData(order.status)
            if idx >= 0:
                self.status_combo.setCurrentIndex(idx)

        rem_status_row.addWidget(self.reminder_spin, 1)
        rem_status_row.addWidget(QLabel(t("common.status")))
        rem_status_row.addWidget(self.status_combo, 1)
        form.addRow(t("preorders.dlg.reminder"), rem_status_row)

        self.emp_combo = QComboBox()
        self.emp_combo.addItem(t("common.unassigned_any_driver"), None)
        for emp in employees:
            self.emp_combo.addItem(emp.display_name, emp.uuid)
        target_emp = order.employee_uuid if order is not None else default_employee_uuid
        if target_emp:
            idx = self.emp_combo.findData(target_emp)
            if idx >= 0:
                self.emp_combo.setCurrentIndex(idx)
        if lock_employee and target_emp:
            self.emp_combo.setEnabled(False)
        form.addRow(t("preorders.dlg.driver"), self.emp_combo)

        self.notes_edit = QLineEdit(order.notes if order else "")
        self.notes_edit.setPlaceholderText(t("preorders.dlg.notes_ph"))
        form.addRow(t("preorders.dlg.notes"), self.notes_edit)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.passenger_edit.setFocus()

    def _maybe_fill_passenger(self, contact: Address) -> None:
        if not self.passenger_edit.text().strip() and contact.display_name != "(Unnamed)":
            self.passenger_edit.setText(contact.display_name)

    def _apply_selected_template(self) -> None:
        if self.tpl_combo is None:
            return
        tpl_uuid = self.tpl_combo.currentData()
        if not tpl_uuid:
            return
        tpl = next((t for t in self._templates if t.uuid == tpl_uuid), None)
        if not tpl:
            return
        if tpl.passenger:
            self.passenger_edit.setText(tpl.passenger)
        if tpl.payer:
            self.payer_edit.setText(tpl.payer)
        if tpl.start_address:
            self.start_edit.setText(tpl.start_address)
        if tpl.destination_address:
            self.dest_edit.setText(tpl.destination_address)
        idx = self.payment_combo.findData(tpl.type_payment)
        if idx >= 0:
            self.payment_combo.setCurrentIndex(idx)

    def _pick_contact_into(self, target_edit: QLineEdit, fill_passenger: bool = True) -> None:
        contact = pick_contact_dialog(
            self._contacts,
            parent=self,
            initial_query=target_edit.text(),
        )
        if contact is None:
            return
        if contact.formatted_address:
            target_edit.setText(contact.formatted_address)
        if fill_passenger:
            self._maybe_fill_passenger(contact)

    def _set_pickup_day_offset(self, days: int) -> None:
        d = date.today() + timedelta(days=days)
        self.date_edit.setDate(QDate(d.year, d.month, d.day))

    def _on_accept(self) -> None:
        has_date = self.date_edit.has_date()
        has_time = self.time_picker.has_time()
        if not has_date and not has_time:
            QMessageBox.warning(
                self,
                t("preorders.dlg.missing_dt_title"),
                t("preorders.dlg.missing_both_msg"),
            )
            self.date_edit.cal_btn.setFocus()
            return
        if not has_date:
            QMessageBox.warning(
                self,
                t("preorders.dlg.missing_dt_title"),
                t("preorders.dlg.missing_date_msg"),
            )
            self.date_edit.cal_btn.setFocus()
            return
        if not has_time:
            QMessageBox.warning(
                self,
                t("preorders.dlg.missing_dt_title"),
                t("preorders.dlg.missing_time_msg"),
            )
            self.time_picker.pick_btn.setFocus()
            return
        if not any(
            f.text().strip() for f in (self.passenger_edit, self.start_edit, self.dest_edit)
        ):
            QMessageBox.warning(
                self,
                t("preorders.dlg.missing_title"),
                t("preorders.dlg.missing_msg"),
            )
            return
        self.accept()

    def build_pre_order(self) -> PreOrder:
        qd = self.date_edit.date()
        qt = self.time_picker.time()
        py_dt = datetime(
            qd.year(),
            qd.month(),
            qd.day(),
            qt.hour(),
            qt.minute(),
            0,
        )
        pickup_ms = int(py_dt.timestamp() * 1000)
        base = self._order or PreOrder()
        return PreOrder(
            uuid=base.uuid,
            pickup_time=pickup_ms,
            passenger=self.passenger_edit.text().strip(),
            phone=self.phone_edit.text().strip(),
            payer=self.payer_edit.text().strip(),
            start_address=self.start_edit.text().strip(),
            destination_address=self.dest_edit.text().strip(),
            type_vehicle=str(self.vehicle_combo.currentData() or "Taxi"),
            type_payment=str(self.payment_combo.currentData() or "Cash"),
            is_bulky=self.bulky_check.isChecked(),
            reminder_minutes=self.reminder_spin.value(),
            status=str(self.status_combo.currentData() or "OPEN"),
            employee_uuid=self.emp_combo.currentData(),
            notes=self.notes_edit.text().strip(),
            updated_at=base.updated_at,
            deleted_at=None,
        )


class PreOrdersView(QWidget):
    """Manage scheduled Pre-Orders over a configurable timespan and export A4 PDFs."""

    data_changed = Signal()

    _HEADERS = (
        "Date",
        "Time",
        "Passenger",
        "Start Address",
        "Destination",
        "Vehicle / Pay",
        "Driver",
        "Status",
        "Notes",
    )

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
        self._items: list[PreOrder] = []

        layout = QVBoxLayout(self)

        # Row 1: Timespan presets, date pickers, status & driver filter, Export PDF
        filter_bar = QHBoxLayout()

        today_btn = QPushButton(t("common.today"))
        today_btn.clicked.connect(lambda: self.set_preset_days(0, 0))
        tmrw_btn = QPushButton(t("common.tomorrow"))
        tmrw_btn.clicked.connect(lambda: self.set_preset_days(1, 1))
        week_btn = QPushButton(t("common.next_7_days"))
        week_btn.clicked.connect(lambda: self.set_preset_days(0, 7))

        filter_bar.addWidget(today_btn)
        filter_bar.addWidget(tmrw_btn)
        filter_bar.addWidget(week_btn)

        filter_bar.addWidget(QLabel(t("common.from")))
        self.from_date_edit = QDateEdit()
        self.from_date_edit.setCalendarPopup(True)
        self.from_date_edit.setDisplayFormat("dd.MM.yyyy")

        filter_bar.addWidget(self.from_date_edit)
        filter_bar.addWidget(QLabel(t("common.to")))
        self.to_date_edit = QDateEdit()
        self.to_date_edit.setCalendarPopup(True)
        self.to_date_edit.setDisplayFormat("dd.MM.yyyy")
        filter_bar.addWidget(self.to_date_edit)

        self.status_filter = QComboBox()
        self.status_filter.addItem(t("preorders.status_open"), "OPEN")
        self.status_filter.addItem(t("preorders.status_all"), None)
        self.status_filter.addItem(label_preorder_status("COMPLETED"), "COMPLETED")
        self.status_filter.addItem(label_preorder_status("CANCELLED"), "CANCELLED")
        self.status_filter.currentIndexChanged.connect(self.refresh)
        filter_bar.addWidget(self.status_filter)

        self.emp_filter: QComboBox | None = None
        if self.current_user.is_admin:
            self.emp_filter = QComboBox()
            self._populate_admin_emp_filter()
            self.emp_filter.currentIndexChanged.connect(self.refresh)
            filter_bar.addWidget(self.emp_filter)

        filter_bar.addStretch(1)

        self.export_pdf_btn = QPushButton(t("preorders.export_pdf"))
        self.export_pdf_btn.setToolTip(t("preorders.export_tip"))
        self.export_pdf_btn.clicked.connect(self.export_pdf)
        filter_bar.addWidget(self.export_pdf_btn)

        layout.addLayout(filter_bar)

        # Row 2: Search + CRUD buttons
        action_bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(t("preorders.search_ph"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh)

        self.add_btn = QPushButton(t("preorders.add"))
        self.add_btn.clicked.connect(self.add_pre_order)

        self.edit_btn = QPushButton(t("common.edit"))
        self.edit_btn.setEnabled(False)
        self.edit_btn.clicked.connect(self.edit_selected)

        self.toggle_done_btn = QPushButton(t("preorders.mark_done"))
        self.toggle_done_btn.setEnabled(False)
        self.toggle_done_btn.clicked.connect(self.toggle_selected_done)

        self.delete_btn = QPushButton(t("common.delete"))
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self.delete_selected)

        self.count_label = QLabel(t("preorders.count_many", n=0))

        action_bar.addWidget(self.search_edit, 1)
        action_bar.addWidget(self.add_btn)
        action_bar.addWidget(self.edit_btn)
        action_bar.addWidget(self.toggle_done_btn)
        action_bar.addWidget(self.delete_btn)
        action_bar.addWidget(self.count_label)
        layout.addLayout(action_bar)

        # Table
        headers = [
            t("preorders.col.date"),
            t("preorders.col.time"),
            t("preorders.col.passenger"),
            t("preorders.col.start"),
            t("preorders.col.dest"),
            t("preorders.col.veh_pay"),
            t("preorders.col.driver"),
            t("preorders.col.status"),
            t("preorders.col.notes"),
        ]
        self.table = QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Interactive)

        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self.edit_selected())
        layout.addWidget(self.table, 1)

        delete_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.table)
        delete_shortcut.activated.connect(self.delete_selected)

        # Default timespan: Today -> Next 7 Days
        self.set_preset_days(0, 7, trigger_refresh=False)
        self.from_date_edit.dateChanged.connect(self._on_dates_changed)
        self.to_date_edit.dateChanged.connect(self._on_dates_changed)

        self.refresh()

    def _populate_admin_emp_filter(self) -> None:
        if self.emp_filter is None:
            return
        current = self.emp_filter.currentData()
        self.emp_filter.blockSignals(True)
        self.emp_filter.clear()
        self.emp_filter.addItem(t("common.all_drivers"), None)
        for emp in self.db.list_employees(include_inactive=True):
            self.emp_filter.addItem(emp.display_name, emp.uuid)
        idx = self.emp_filter.findData(current)
        if idx >= 0:
            self.emp_filter.setCurrentIndex(idx)
        self.emp_filter.blockSignals(False)

    def selected_date_range(self) -> tuple[date, date]:
        qd_from = self.from_date_edit.date()
        qd_to = self.to_date_edit.date()
        d_from = date(qd_from.year(), qd_from.month(), qd_from.day())
        d_to = date(qd_to.year(), qd_to.month(), qd_to.day())
        if d_to < d_from:
            d_to = d_from
        return d_from, d_to

    def set_preset_days(
        self, start_offset: int, end_offset: int, trigger_refresh: bool = True
    ) -> None:
        d_from = date.today() + timedelta(days=start_offset)
        d_to = date.today() + timedelta(days=end_offset)
        self.from_date_edit.blockSignals(True)
        self.to_date_edit.blockSignals(True)
        self.from_date_edit.setDate(QDate(d_from.year, d_from.month, d_from.day))
        self.to_date_edit.setDate(QDate(d_to.year, d_to.month, d_to.day))
        self.from_date_edit.blockSignals(False)
        self.to_date_edit.blockSignals(False)
        if trigger_refresh:
            self.refresh()

    def _on_dates_changed(self) -> None:
        if self.to_date_edit.date() < self.from_date_edit.date():
            self.to_date_edit.blockSignals(True)
            self.to_date_edit.setDate(self.from_date_edit.date())
            self.to_date_edit.blockSignals(False)
        self.refresh()

    def _active_employee_scope(self) -> tuple[str | None, bool]:
        if self.current_user.is_admin:
            chosen = self.emp_filter.currentData() if self.emp_filter else None
            return (str(chosen) if chosen else None, False)
        return (self.current_user.employee_uuid, True)

    def refresh(self) -> None:
        if self.emp_filter is not None:
            self._populate_admin_emp_filter()
        selected_uuid = self._selected_uuid()
        d_from, d_to = self.selected_date_range()
        start_ms, end_ms = _date_to_range_ms(d_from, d_to)
        emp_uuid, include_unassigned = self._active_employee_scope()
        status = self.status_filter.currentData()

        self._items = self.db.list_pre_orders(
            start_ms=start_ms,
            end_ms=end_ms,
            employee_uuid=emp_uuid,
            include_unassigned=include_unassigned,
            status=str(status) if status else None,
            include_deleted=False,
            search=self.search_edit.text().strip(),
        )
        emps = {e.uuid: e for e in self.db.list_employees(include_inactive=True)}

        self.table.setRowCount(len(self._items))
        reselect_row = -1
        for r, order in enumerate(self._items):
            dt = datetime.fromtimestamp(order.pickup_time / 1000.0)
            emp = emps.get(order.employee_uuid or "")
            veh_pay = label_payment(order.type_payment)
            if order.type_vehicle != "Taxi":
                veh_pay = f"{label_vehicle(order.type_vehicle)} / {veh_pay}"
            if order.is_bulky:
                veh_pay += f" [{t('preorders.bulky_tag')}]"

            passenger_col = order.passenger
            if order.payer:
                passenger_col = f"{passenger_col} ({order.payer})" if passenger_col else order.payer

            vals = (
                dt.strftime("%d.%m.%Y"),
                dt.strftime("%H:%M"),
                passenger_col,
                order.start_address,
                order.destination_address,
                veh_pay,
                emp.display_name if emp else t("common.any"),
                label_preorder_status(order.status),
                order.notes,
            )
            for c, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, order.uuid)
                self.table.setItem(r, c, item)
            if order.uuid == selected_uuid:
                reselect_row = r

        if reselect_row >= 0:
            self.table.selectRow(reselect_row)

        count_text = (
            t("preorders.count_one")
            if len(self._items) == 1
            else t("preorders.count_many", n=len(self._items))
        )
        self.count_label.setText(count_text)
        self._update_buttons()
        self._schedule_repaint()

    def _schedule_repaint(self) -> None:
        self.table.viewport().update()
        self.update()
        QTimer.singleShot(0, self.table.viewport().update)

    def _selected_uuid(self) -> str | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _update_buttons(self) -> None:
        uid = self._selected_uuid()
        has = uid is not None
        self.edit_btn.setEnabled(has)
        self.delete_btn.setEnabled(has)
        self.toggle_done_btn.setEnabled(has)
        if has:
            order = next((o for o in self._items if o.uuid == uid), None)
            if order and order.status == "COMPLETED":
                self.toggle_done_btn.setText(t("preorders.reopen"))
            else:
                self.toggle_done_btn.setText(t("preorders.mark_done"))

    def add_pre_order(self) -> None:
        dlg = PreOrderDialog(
            contacts=self.db.list_addresses(include_deleted=False),
            templates=self.db.list_ride_templates(include_deleted=False),
            employees=self.db.list_employees(include_inactive=False),
            default_employee_uuid=self.current_user.employee_uuid,
            lock_employee=False,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_pre_order(dlg.build_pre_order(), touch_updated_at=True)
            self.refresh()
            self.data_changed.emit()

    def edit_selected(self) -> None:
        uid = self._selected_uuid()
        existing = self.db.get_pre_order(uid) if uid else None
        if not existing:
            return
        dlg = PreOrderDialog(
            contacts=self.db.list_addresses(include_deleted=False),
            templates=self.db.list_ride_templates(include_deleted=False),
            employees=self.db.list_employees(include_inactive=False),
            order=existing,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_pre_order(dlg.build_pre_order(), touch_updated_at=True)
            self.refresh()
            self.data_changed.emit()

    def toggle_selected_done(self) -> None:
        uid = self._selected_uuid()
        existing = self.db.get_pre_order(uid) if uid else None
        if not existing:
            return
        existing.status = "OPEN" if existing.status == "COMPLETED" else "COMPLETED"
        self.db.save_pre_order(existing, touch_updated_at=True)
        self.refresh()
        self.data_changed.emit()

    def delete_selected(self) -> None:
        uid = self._selected_uuid()
        existing = self.db.get_pre_order(uid) if uid else None
        if not existing:
            return
        dt = datetime.fromtimestamp(existing.pickup_time / 1000.0).strftime("%d.%m.%Y %H:%M")
        answer = QMessageBox.question(
            self,
            t("preorders.del.title"),
            t(
                "preorders.del.msg",
                name=existing.passenger or existing.start_address,
                dt=dt,
            ),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.db.soft_delete_pre_order(uid)
            self.refresh()
            self.data_changed.emit()

    def export_pdf(self) -> None:
        d_from, d_to = self.selected_date_range()
        cfg = load_config(self._config_path)
        default_dir = resolve_pdf_output_dir(cfg.pdf_output_dir)
        if d_from == d_to:
            default_name = f"PreOrders_{d_from.isoformat()}.pdf"
        else:
            default_name = f"PreOrders_{d_from.isoformat()}_to_{d_to.isoformat()}.pdf"

        chosen_path, _ = QFileDialog.getSaveFileName(
            self,
            t("preorders.pdf.save_title"),
            str(default_dir / default_name),
            t("preorders.pdf.filter"),
        )
        if not chosen_path:
            return
        if not chosen_path.lower().endswith(".pdf"):
            chosen_path += ".pdf"

        emps = {e.uuid: e for e in self.db.list_employees(include_inactive=True)}
        profile = self.db.get_profile()
        company = profile.company_name if profile else ""

        emp_uuid, _inc = self._active_employee_scope()
        if emp_uuid and emp_uuid in emps:
            scope = emps[emp_uuid].display_name
        elif self.current_user.is_admin:
            scope = t("common.all_drivers")
        else:
            scope = self.current_user.username

        try:
            out_path = export_preorders_pdf(
                output_path=Path(chosen_path),
                orders=self._items,
                start_date=d_from,
                end_date=d_to,
                employees_by_uuid=emps,
                company_name=company,
                scope_label=scope,
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, t("preorders.pdf.failed_title"), str(exc))
            return

        answer = QMessageBox.question(
            self,
            t("preorders.pdf.done_title"),
            t("preorders.pdf.done_msg", n=len(self._items), path=out_path),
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
