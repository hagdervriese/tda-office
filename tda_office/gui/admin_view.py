"""Admin-only management UI: Employees, Driver Users, and Allowed TD-Assist Devices (EN/DE)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.config import AppConfig, load_config, save_config
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import t
from tda_office.core.models import (
    DiscoveredDevice,
    Employee,
    PairedDevice,
    PairResult,
    PingInfo,
    ProfileInfo,
)
from tda_office.gui.workers import DiscoverWorker, PairWorker, TestConnectionWorker


def _fmt_ms(ms: int) -> str:
    if ms <= 0:
        return t("common.never")
    try:
        return datetime.fromtimestamp(ms / 1000.0).strftime("%d.%m.%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return t("common.never")


class EmployeeDialog(QDialog):
    """Add or edit an Employee (driver contact record)."""

    def __init__(self, employee: Employee | None = None, parent=None) -> None:
        super().__init__(parent)
        self._emp = employee or Employee()
        self.setWindowTitle(t("admin.emp.dlg.edit") if employee else t("admin.emp.dlg.new"))
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.driver_id_edit = QLineEdit(self._emp.driver_id)
        self.driver_id_edit.setPlaceholderText("e.g. 112")
        self.last_name_edit = QLineEdit(self._emp.last_name)
        self.first_name_edit = QLineEdit(self._emp.first_name)
        self.phone_edit = QLineEdit(self._emp.phone)
        self.email_edit = QLineEdit(self._emp.email)
        self.notes_edit = QLineEdit(self._emp.notes)
        self.active_check = QCheckBox(t("admin.emp.dlg.active"))
        self.active_check.setChecked(self._emp.active)

        form.addRow(t("admin.emp.dlg.driver_id"), self.driver_id_edit)
        form.addRow(f"{t('admin.emp.col.last')}:", self.last_name_edit)
        form.addRow(f"{t('admin.emp.col.first')}:", self.first_name_edit)
        form.addRow(f"{t('admin.emp.col.phone')}:", self.phone_edit)
        form.addRow(t("admin.emp.dlg.email"), self.email_edit)
        form.addRow(t("admin.emp.dlg.notes"), self.notes_edit)
        form.addRow("", self.active_check)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.driver_id_edit.setFocus()

    def _on_accept(self) -> None:
        if not any(
            f.text().strip()
            for f in (self.driver_id_edit, self.last_name_edit, self.first_name_edit)
        ):
            QMessageBox.warning(
                self, t("contacts.dlg.missing_title"), t("admin.emp.dlg.missing")
            )
            return
        self.accept()

    def build_employee(self) -> Employee:
        return Employee(
            uuid=self._emp.uuid,
            driver_id=self.driver_id_edit.text().strip(),
            first_name=self.first_name_edit.text().strip(),
            last_name=self.last_name_edit.text().strip(),
            phone=self.phone_edit.text().strip(),
            email=self.email_edit.text().strip(),
            notes=self.notes_edit.text().strip(),
            active=self.active_check.isChecked(),
            created_at=self._emp.created_at,
            updated_at=self._emp.updated_at,
        )


class CreateDriverUserDialog(QDialog):
    """Create a DRIVER login linked to an Employee."""

    def __init__(self, employees: list[Employee], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("admin.user.dlg.title"))
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.emp_combo = QComboBox()
        for emp in employees:
            self.emp_combo.addItem(emp.display_name, emp.uuid)

        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("e.g. hans")

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText(t("admin.user.dlg.pw_ph"))

        self.confirm_edit = QLineEdit()
        self.confirm_edit.setEchoMode(QLineEdit.EchoMode.Password)

        form.addRow(t("admin.user.dlg.employee"), self.emp_combo)
        form.addRow(t("admin.user.dlg.username"), self.username_edit)
        form.addRow(t("setup.password"), self.password_edit)
        form.addRow(t("setup.confirm"), self.confirm_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t("admin.user.dlg.create_btn"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.username_edit.setFocus()

    def _on_accept(self) -> None:
        if self.emp_combo.count() == 0:
            QMessageBox.warning(
                self, t("admin.user.no_emps_title"), t("admin.user.dlg.no_emp")
            )
            return
        if not self.username_edit.text().strip():
            QMessageBox.warning(self, t("setup.missing_user_title"), t("setup.missing_user_msg"))
            return
        if len(self.password_edit.text()) < 4:
            QMessageBox.warning(self, t("setup.weak_pw_title"), t("setup.weak_pw_msg"))
            return
        if self.password_edit.text() != self.confirm_edit.text():
            QMessageBox.warning(self, t("setup.mismatch_title"), t("setup.mismatch_msg"))
            return
        self.accept()

    def values(self) -> tuple[str, str, str]:
        return (
            self.username_edit.text().strip(),
            self.password_edit.text(),
            str(self.emp_combo.currentData()),
        )


class DeviceDialog(QDialog):
    """Pair a new TD-Assist phone or edit/assign an existing Allowed Device."""

    def __init__(
        self,
        employees: list[Employee],
        device: PairedDevice | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._device = device or PairedDevice()
        self._discover_worker: DiscoverWorker | None = None
        self._pair_worker: PairWorker | None = None
        self._test_worker: TestConnectionWorker | None = None

        self.setWindowTitle(t("admin.dev.dlg.edit") if device else t("admin.dev.dlg.new"))
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)

        intro = QLabel(t("admin.dev.dlg.intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()

        self.name_edit = QLineEdit(self._device.device_name)
        self.name_edit.setPlaceholderText(t("admin.dev.dlg.name_ph"))

        self.emp_combo = QComboBox()
        self.emp_combo.addItem(t("common.unassigned"), None)
        for emp in employees:
            self.emp_combo.addItem(emp.display_name, emp.uuid)
        if self._device.employee_uuid:
            idx = self.emp_combo.findData(self._device.employee_uuid)
            if idx >= 0:
                self.emp_combo.setCurrentIndex(idx)

        host_row = QHBoxLayout()
        self.host_edit = QLineEdit(self._device.last_host)
        self.host_edit.setPlaceholderText(t("admin.dev.dlg.host_ph"))
        self.find_btn = QPushButton(t("admin.dev.dlg.find"))
        self.find_btn.clicked.connect(self._on_discover)
        host_row.addWidget(self.host_edit, 1)
        host_row.addWidget(self.find_btn)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(self._device.port))

        token_row = QHBoxLayout()
        self.token_edit = QLineEdit(self._device.sync_token)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(t("admin.dev.dlg.token_ph"))
        self.show_btn = QPushButton(t("common.show"))
        self.show_btn.setCheckable(True)
        self.show_btn.toggled.connect(self._toggle_token)
        token_row.addWidget(self.token_edit, 1)
        token_row.addWidget(self.show_btn)

        self.device_id_edit = QLineEdit(self._device.device_id)
        self.device_id_edit.setPlaceholderText(t("admin.dev.dlg.device_id_ph"))

        self.allowed_check = QCheckBox(t("admin.dev.dlg.allowed"))
        self.allowed_check.setChecked(self._device.is_allowed)

        form.addRow(t("admin.dev.dlg.name"), self.name_edit)
        form.addRow(t("admin.dev.dlg.emp"), self.emp_combo)
        form.addRow(t("admin.dev.dlg.host"), host_row)
        form.addRow(t("admin.dev.dlg.port"), self.port_spin)
        form.addRow(t("admin.dev.dlg.token"), token_row)
        form.addRow(t("admin.dev.dlg.device_id"), self.device_id_edit)
        form.addRow("", self.allowed_check)
        layout.addLayout(form)

        action_row = QHBoxLayout()
        self.pair_btn = QPushButton(t("admin.dev.dlg.pair_auto"))
        self.pair_btn.clicked.connect(self._on_pair)
        self.test_btn = QPushButton(t("admin.dev.dlg.test"))
        self.test_btn.clicked.connect(self._on_test)
        action_row.addWidget(self.pair_btn)
        action_row.addWidget(self.test_btn)
        action_row.addStretch(1)
        layout.addLayout(action_row)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _toggle_token(self, checked: bool) -> None:
        self.token_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self.show_btn.setText(t("common.hide") if checked else t("common.show"))

    def _set_busy(self, busy: bool) -> None:
        self.find_btn.setEnabled(not busy)
        self.pair_btn.setEnabled(not busy)
        self.test_btn.setEnabled(not busy)

    def _current_app_cfg(self) -> AppConfig:
        return AppConfig(
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            sync_token=self.token_edit.text().strip(),
            timeout_seconds=10,
        )

    def _on_discover(self) -> None:
        if self._discover_worker and self._discover_worker.isRunning():
            return
        self._set_busy(True)
        self.status_label.setText(t("admin.dev.dlg.scanning"))
        self._discover_worker = DiscoverWorker(timeout_seconds=2.0, parent=self)
        self._discover_worker.succeeded.connect(self._on_discover_done)
        self._discover_worker.failed.connect(self._on_worker_err)
        self._discover_worker.start()

    def _on_discover_done(self, devices: list[DiscoveredDevice]) -> None:
        self._set_busy(False)
        if not devices:
            self.status_label.setText(t("admin.dev.dlg.none_found"))
            return
        chosen = devices[0]
        if len(devices) > 1:
            labels = [
                f"{d.device_name} — {d.host}:{d.http_port}"
                + (t("admin.dev.dlg.pairing_open_hint") if d.pairing_open else "")
                for d in devices
            ]
            pick, ok = QInputDialog.getItem(
                self, t("admin.dev.dlg.select_title"), t("admin.dev.dlg.select_label"), labels, 0, False
            )
            if not ok:
                return
            chosen = devices[labels.index(pick)]
        self.host_edit.setText(chosen.host)
        self.port_spin.setValue(int(chosen.http_port))
        if chosen.device_id:
            self.device_id_edit.setText(chosen.device_id)
        if not self.name_edit.text().strip():
            self.name_edit.setText(chosen.device_name)
        hint = t("admin.dev.dlg.pairing_open_hint") if chosen.pairing_open else ""
        self.status_label.setText(
            t("admin.dev.dlg.found", name=chosen.device_name, host=chosen.host, port=chosen.http_port, hint=hint)
        )

    def _on_pair(self) -> None:
        if self._pair_worker and self._pair_worker.isRunning():
            return
        self._set_busy(True)
        self.status_label.setText(t("admin.dev.dlg.pairing"))
        self._pair_worker = PairWorker(self._current_app_cfg(), parent=self)
        self._pair_worker.succeeded.connect(self._on_pair_ok)
        self._pair_worker.failed.connect(self._on_worker_err)
        self._pair_worker.start()

    def _on_pair_ok(self, res: PairResult) -> None:
        self._set_busy(False)
        self.host_edit.setText(res.host)
        self.port_spin.setValue(int(res.port))
        self.token_edit.setText(res.sync_token)
        if res.device_id:
            self.device_id_edit.setText(res.device_id)
        if not self.name_edit.text().strip():
            self.name_edit.setText(res.device_name or res.driver_name or f"TD-Assist ({res.host})")
        self.status_label.setText(t("admin.dev.dlg.paired_ok", host=res.host, port=res.port))

    def _on_test(self) -> None:
        if self._test_worker and self._test_worker.isRunning():
            return
        self._set_busy(True)
        self.status_label.setText(t("admin.dev.dlg.testing"))
        self._test_worker = TestConnectionWorker(self._current_app_cfg(), parent=self)
        self._test_worker.succeeded.connect(self._on_test_ok)
        self._test_worker.failed.connect(self._on_worker_err)
        self._test_worker.start()

    def _on_test_ok(self, ping: PingInfo, profile: ProfileInfo) -> None:
        self._set_busy(False)
        if ping.device_id and not self.device_id_edit.text().strip():
            self.device_id_edit.setText(ping.device_id)
        who = " ".join(p for p in (profile.driver_id, profile.driver_name) if p).strip()
        self.status_label.setText(
            t("admin.dev.dlg.connected", ver=ping.app_version or "?", who=f" — {who}" if who else "")
        )

    def _on_worker_err(self, err: str) -> None:
        self._set_busy(False)
        self.status_label.setText(t("admin.dev.dlg.failed", err=err))

    def _on_accept(self) -> None:
        if not self.host_edit.text().strip():
            QMessageBox.warning(
                self, t("admin.dev.dlg.missing_host_title"), t("admin.dev.dlg.missing_host_msg")
            )
            return
        if not self.token_edit.text().strip():
            QMessageBox.warning(
                self, t("admin.dev.dlg.missing_token_title"), t("admin.dev.dlg.missing_token_msg")
            )
            return
        self.accept()

    def build_device(self) -> PairedDevice:
        host = self.host_edit.text().strip()
        port = self.port_spin.value()
        dev_id = self.device_id_edit.text().strip() or f"legacy:{host}:{port}"
        return PairedDevice(
            uuid=self._device.uuid,
            device_id=dev_id,
            device_name=self.name_edit.text().strip() or f"TD-Assist ({host})",
            last_host=host,
            port=port,
            sync_token=self.token_edit.text().strip(),
            employee_uuid=self.emp_combo.currentData(),
            is_allowed=self.allowed_check.isChecked(),
            last_seen_at=self._device.last_seen_at,
            last_directory_sync_at=self._device.last_directory_sync_at,
            last_local_directory_push_at=self._device.last_local_directory_push_at,
            last_preorders_sync_at=self._device.last_preorders_sync_at,
            last_local_preorders_push_at=self._device.last_local_preorders_push_at,
            last_shifts_sync_at=self._device.last_shifts_sync_at,
            created_at=self._device.created_at,
            updated_at=self._device.updated_at,
        )


class AdminView(QWidget):
    """Superuser console: Employees, Users, Allowed TD-Assist Devices, and System/Backup."""

    data_changed = Signal()
    config_saved = Signal(object)
    backup_created = Signal(str)

    def __init__(
        self,
        db: TdaDatabase,
        legacy_config: AppConfig | None = None,
        config_path: Path | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self._config_path = config_path
        self._legacy_config = legacy_config or load_config(config_path)

        layout = QVBoxLayout(self)
        self.subtabs = QTabWidget(self)
        self.subtabs.addTab(self._build_employees_tab(), t("admin.tab.employees"))
        self.subtabs.addTab(self._build_users_tab(), t("admin.tab.users"))
        self.subtabs.addTab(self._build_devices_tab(), t("admin.tab.devices"))
        self.subtabs.addTab(self._build_system_tab(), t("admin.tab.system"))
        layout.addWidget(self.subtabs)

        self.refresh_all()

    def refresh_all(self) -> None:
        self._refresh_employees()
        self._refresh_users()
        self._refresh_devices()

    @staticmethod
    def _flush_table(table: QTableWidget) -> None:
        table.viewport().update()
        QTimer.singleShot(0, table.viewport().update)

    # Employees Tab
    def _build_employees_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        add_btn = QPushButton(t("admin.emp.add"))
        add_btn.clicked.connect(self._add_employee)
        self.emp_edit_btn = QPushButton(t("common.edit"))
        self.emp_edit_btn.setEnabled(False)
        self.emp_edit_btn.clicked.connect(self._edit_employee)
        self.emp_del_btn = QPushButton(t("common.delete"))
        self.emp_del_btn.setEnabled(False)
        self.emp_del_btn.clicked.connect(self._delete_employee)
        bar.addWidget(add_btn)
        bar.addWidget(self.emp_edit_btn)
        bar.addWidget(self.emp_del_btn)
        bar.addStretch(1)
        layout.addLayout(bar)

        self.emp_table = QTableWidget(0, 7)
        self.emp_table.setHorizontalHeaderLabels(
            [
                t("admin.emp.col.driver_id"),
                t("admin.emp.col.last"),
                t("admin.emp.col.first"),
                t("admin.emp.col.phone"),
                t("admin.emp.col.user"),
                t("admin.emp.col.device"),
                t("admin.emp.col.status"),
            ]
        )
        self.emp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.emp_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.emp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.emp_table.setAlternatingRowColors(True)
        self.emp_table.verticalHeader().setVisible(False)
        self.emp_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.emp_table.itemSelectionChanged.connect(self._update_emp_buttons)
        self.emp_table.cellDoubleClicked.connect(lambda _r, _c: self._edit_employee())
        layout.addWidget(self.emp_table, 1)
        return page

    def _selected_emp_uuid(self) -> str | None:
        rows = self.emp_table.selectionModel().selectedRows() if self.emp_table.selectionModel() else []
        if not rows:
            return None
        item = self.emp_table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _update_emp_buttons(self) -> None:
        has = self._selected_emp_uuid() is not None
        self.emp_edit_btn.setEnabled(has)
        self.emp_del_btn.setEnabled(has)

    def _refresh_employees(self) -> None:
        emps = self.db.list_employees(include_inactive=True)
        users_by_emp = {u.employee_uuid: u for u in self.db.list_users() if u.employee_uuid}
        devs_by_emp = {d.employee_uuid: d for d in self.db.list_devices() if d.employee_uuid}

        self.emp_table.setRowCount(len(emps))
        for r, emp in enumerate(emps):
            user = users_by_emp.get(emp.uuid)
            dev = devs_by_emp.get(emp.uuid)
            vals = (
                emp.driver_id,
                emp.last_name,
                emp.first_name,
                emp.phone,
                user.username if user else "—",
                dev.label if dev else "—",
                t("common.active") if emp.active else t("common.inactive"),
            )
            for c, text in enumerate(vals):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, emp.uuid)
                self.emp_table.setItem(r, c, it)
        self._update_emp_buttons()
        self._flush_table(self.emp_table)

    def _add_employee(self) -> None:
        dlg = EmployeeDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_employee(dlg.build_employee())
            self.refresh_all()
            self.data_changed.emit()

    def _edit_employee(self) -> None:
        uid = self._selected_emp_uuid()
        if not uid:
            return
        emp = self.db.get_employee(uid)
        if not emp:
            return
        dlg = EmployeeDialog(employee=emp, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_employee(dlg.build_employee())
            self.refresh_all()
            self.data_changed.emit()

    def _delete_employee(self) -> None:
        uid = self._selected_emp_uuid()
        if not uid:
            return
        emp = self.db.get_employee(uid)
        if not emp:
            return
        if (
            QMessageBox.question(
                self, t("admin.emp.del.title"), t("admin.emp.del.msg", name=emp.display_name)
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.db.delete_employee(uid)
            self.refresh_all()
            self.data_changed.emit()

    # Users Tab
    def _build_users_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        add_btn = QPushButton(t("admin.user.add"))
        add_btn.clicked.connect(self._add_driver_user)
        self.user_pw_btn = QPushButton(t("admin.user.reset_pw"))
        self.user_pw_btn.setEnabled(False)
        self.user_pw_btn.clicked.connect(self._reset_user_password)
        self.user_toggle_btn = QPushButton(t("admin.user.toggle"))
        self.user_toggle_btn.setEnabled(False)
        self.user_toggle_btn.clicked.connect(self._toggle_user_active)
        self.user_del_btn = QPushButton(t("common.delete"))
        self.user_del_btn.setEnabled(False)
        self.user_del_btn.clicked.connect(self._delete_user)
        bar.addWidget(add_btn)
        bar.addWidget(self.user_pw_btn)
        bar.addWidget(self.user_toggle_btn)
        bar.addWidget(self.user_del_btn)
        bar.addStretch(1)
        layout.addLayout(bar)

        self.user_table = QTableWidget(0, 4)
        self.user_table.setHorizontalHeaderLabels(
            [
                t("admin.user.col.username"),
                t("admin.user.col.role"),
                t("admin.user.col.employee"),
                t("admin.user.col.status"),
            ]
        )
        self.user_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.user_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.user_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.user_table.setAlternatingRowColors(True)
        self.user_table.verticalHeader().setVisible(False)
        self.user_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.user_table.itemSelectionChanged.connect(self._update_user_buttons)
        layout.addWidget(self.user_table, 1)
        return page

    def _selected_user_uuid(self) -> str | None:
        rows = self.user_table.selectionModel().selectedRows() if self.user_table.selectionModel() else []
        if not rows:
            return None
        item = self.user_table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _update_user_buttons(self) -> None:
        uid = self._selected_user_uuid()
        user = self.db.get_user(uid) if uid else None
        self.user_pw_btn.setEnabled(user is not None)
        self.user_toggle_btn.setEnabled(user is not None and not user.is_admin)
        self.user_del_btn.setEnabled(user is not None and not user.is_admin)

    def _refresh_users(self) -> None:
        users = self.db.list_users(include_inactive=True)
        emps = {e.uuid: e for e in self.db.list_employees(include_inactive=True)}

        self.user_table.setRowCount(len(users))
        for r, user in enumerate(users):
            emp = emps.get(user.employee_uuid or "")
            emp_text = (
                t("admin.user.superuser")
                if user.is_admin
                else (emp.display_name if emp else "—")
            )
            vals = (
                user.username,
                user.role,
                emp_text,
                t("common.active") if user.active else t("common.disabled"),
            )
            for c, text in enumerate(vals):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, user.uuid)
                self.user_table.setItem(r, c, it)
        self._update_user_buttons()
        self._flush_table(self.user_table)

    def _add_driver_user(self) -> None:
        used_emp_ids = {u.employee_uuid for u in self.db.list_users() if u.employee_uuid}
        available = [
            e for e in self.db.list_employees(include_inactive=False) if e.uuid not in used_emp_ids
        ]
        if not available:
            QMessageBox.information(
                self, t("admin.user.no_emps_title"), t("admin.user.no_emps_msg")
            )
            return
        dlg = CreateDriverUserDialog(available, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            username, password, emp_uuid = dlg.values()
            try:
                self.db.create_user(
                    username=username, password=password, role="DRIVER", employee_uuid=emp_uuid
                )
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, t("admin.user.err_title"), str(exc))
                return
            self.refresh_all()
            self.data_changed.emit()

    def _reset_user_password(self) -> None:
        uid = self._selected_user_uuid()
        user = self.db.get_user(uid) if uid else None
        if not user:
            return
        new_pw, ok = QInputDialog.getText(
            self,
            t("admin.user.reset_pw"),
            t("admin.user.reset_prompt", user=user.username),
            QLineEdit.EchoMode.Password,
        )
        if not ok:
            return
        if len(new_pw) < 4:
            QMessageBox.warning(self, t("setup.weak_pw_title"), t("setup.weak_pw_msg"))
            return
        self.db.update_user_password(user.uuid, new_pw)
        QMessageBox.information(
            self,
            t("admin.user.pw_updated_title"),
            t("admin.user.pw_updated_msg", user=user.username),
        )

    def _toggle_user_active(self) -> None:
        uid = self._selected_user_uuid()
        user = self.db.get_user(uid) if uid else None
        if not user or user.is_admin:
            return
        self.db.set_user_active(user.uuid, not user.active)
        self.refresh_all()

    def _delete_user(self) -> None:
        uid = self._selected_user_uuid()
        user = self.db.get_user(uid) if uid else None
        if not user or user.is_admin:
            return
        if (
            QMessageBox.question(
                self, t("admin.user.del.title"), t("admin.user.del.msg", user=user.username)
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.db.delete_user(user.uuid)
            self.refresh_all()
            self.data_changed.emit()

    # Allowed Devices Tab
    def _build_devices_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)

        bar = QHBoxLayout()
        pair_btn = QPushButton(t("admin.dev.pair_new"))
        pair_btn.clicked.connect(self._pair_new_device)
        self.dev_edit_btn = QPushButton(t("admin.dev.edit_assign"))
        self.dev_edit_btn.setEnabled(False)
        self.dev_edit_btn.clicked.connect(self._edit_device)
        self.dev_toggle_btn = QPushButton(t("admin.dev.toggle"))
        self.dev_toggle_btn.setEnabled(False)
        self.dev_toggle_btn.clicked.connect(self._toggle_device_allowed)
        self.dev_del_btn = QPushButton(t("common.remove"))
        self.dev_del_btn.setEnabled(False)
        self.dev_del_btn.clicked.connect(self._delete_device)

        self.import_legacy_btn = QPushButton(t("admin.dev.import_legacy"))
        self.import_legacy_btn.clicked.connect(self._import_legacy_device)

        bar.addWidget(pair_btn)
        bar.addWidget(self.dev_edit_btn)
        bar.addWidget(self.dev_toggle_btn)
        bar.addWidget(self.dev_del_btn)
        bar.addStretch(1)
        bar.addWidget(self.import_legacy_btn)
        layout.addLayout(bar)

        self.dev_table = QTableWidget(0, 6)
        self.dev_table.setHorizontalHeaderLabels(
            [
                t("admin.dev.col.name"),
                t("admin.dev.col.emp"),
                t("admin.dev.col.access"),
                t("admin.dev.col.host"),
                t("admin.dev.col.id"),
                t("admin.dev.col.seen"),
            ]
        )
        self.dev_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dev_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.dev_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dev_table.setAlternatingRowColors(True)
        self.dev_table.verticalHeader().setVisible(False)
        self.dev_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.dev_table.itemSelectionChanged.connect(self._update_dev_buttons)
        self.dev_table.cellDoubleClicked.connect(lambda _r, _c: self._edit_device())
        layout.addWidget(self.dev_table, 1)
        return page

    def _selected_dev_uuid(self) -> str | None:
        rows = self.dev_table.selectionModel().selectedRows() if self.dev_table.selectionModel() else []
        if not rows:
            return None
        item = self.dev_table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _update_dev_buttons(self) -> None:
        has = self._selected_dev_uuid() is not None
        self.dev_edit_btn.setEnabled(has)
        self.dev_toggle_btn.setEnabled(has)
        self.dev_del_btn.setEnabled(has)

    def _refresh_devices(self) -> None:
        devices = self.db.list_devices()
        emps = {e.uuid: e for e in self.db.list_employees(include_inactive=True)}

        show_import = bool(
            not devices
            and self._legacy_config is not None
            and self._legacy_config.is_configured()
        )
        self.import_legacy_btn.setVisible(show_import)

        self.dev_table.setRowCount(len(devices))
        for r, dev in enumerate(devices):
            emp = emps.get(dev.employee_uuid or "")
            vals = (
                dev.device_name or dev.label,
                emp.display_name if emp else t("common.unassigned"),
                t("common.allowed") if dev.is_allowed else t("common.disabled"),
                f"{dev.last_host}:{dev.port}",
                dev.device_id,
                _fmt_ms(dev.last_seen_at),
            )
            for c, text in enumerate(vals):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, dev.uuid)
                self.dev_table.setItem(r, c, it)
        self._update_dev_buttons()
        self._flush_table(self.dev_table)

    def _pair_new_device(self) -> None:
        emps = self.db.list_employees(include_inactive=False)
        dlg = DeviceDialog(employees=emps, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            dev = dlg.build_device()
            existing = self.db.get_device_by_device_id(dev.device_id)
            if existing is not None:
                dev.uuid = existing.uuid
            self.db.save_device(dev)
            self.refresh_all()
            self.data_changed.emit()

    def _edit_device(self) -> None:
        uid = self._selected_dev_uuid()
        dev = self.db.get_device(uid) if uid else None
        if not dev:
            return
        emps = self.db.list_employees(include_inactive=False)
        dlg = DeviceDialog(employees=emps, device=dev, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_device(dlg.build_device())
            self.refresh_all()
            self.data_changed.emit()

    def _toggle_device_allowed(self) -> None:
        uid = self._selected_dev_uuid()
        dev = self.db.get_device(uid) if uid else None
        if not dev:
            return
        dev.is_allowed = not dev.is_allowed
        self.db.save_device(dev)
        self.refresh_all()
        self.data_changed.emit()

    def _delete_device(self) -> None:
        uid = self._selected_dev_uuid()
        dev = self.db.get_device(uid) if uid else None
        if not dev:
            return
        if (
            QMessageBox.question(
                self, t("admin.dev.del.title"), t("admin.dev.del.msg", label=dev.label)
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.db.delete_device(dev.uuid)
            self.refresh_all()
            self.data_changed.emit()

    def _import_legacy_device(self) -> None:
        if not self._legacy_config or not self._legacy_config.is_configured():
            return
        cfg = self._legacy_config
        emps = self.db.list_employees(include_inactive=False)
        prefill = PairedDevice(
            device_id=f"legacy:{cfg.host}:{cfg.port}",
            device_name=f"TD-Assist ({cfg.host})",
            last_host=cfg.host,
            port=cfg.port,
            sync_token=cfg.sync_token,
            is_allowed=True,
        )
        dlg = DeviceDialog(employees=emps, device=prefill, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_device(dlg.build_device())
            self.refresh_all()
            self.data_changed.emit()

    # Office Settings & Backup Tab (Admin-only)
    def _build_system_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setSpacing(14)

        cfg = self._legacy_config

        # Group 1: Sync & Automatic Backup Settings
        settings_group = QGroupBox(t("admin.sys.settings_group"), page)
        s_layout = QVBoxLayout(settings_group)
        form = QFormLayout()

        self.timeout_spin = QSpinBox(settings_group)
        self.timeout_spin.setRange(2, 60)
        self.timeout_spin.setSuffix(" s")
        self.timeout_spin.setValue(int(cfg.timeout_seconds))
        form.addRow(t("settings.timeout"), self.timeout_spin)

        self.backup_check = QCheckBox(t("settings.backup_check"), settings_group)
        self.backup_check.setChecked(bool(cfg.backup_before_sync))
        form.addRow("", self.backup_check)

        self.max_backups_spin = QSpinBox(settings_group)
        self.max_backups_spin.setRange(1, 100)
        self.max_backups_spin.setValue(int(cfg.max_backups))
        form.addRow(t("settings.max_backups"), self.max_backups_spin)

        pdf_row = QHBoxLayout()
        self.pdf_viewer_edit = QLineEdit(cfg.pdf_viewer, settings_group)
        self.pdf_viewer_edit.setPlaceholderText(t("settings.pdf_viewer_ph"))
        self.pdf_viewer_edit.setClearButtonEnabled(True)
        self.pdf_browse_btn = QPushButton(t("settings.pdf_browse"), settings_group)
        self.pdf_browse_btn.clicked.connect(self._browse_pdf_viewer)
        pdf_row.addWidget(self.pdf_viewer_edit, 1)
        pdf_row.addWidget(self.pdf_browse_btn)
        form.addRow(t("settings.pdf_viewer"), pdf_row)

        pdf_dir_row = QHBoxLayout()
        self.pdf_dir_edit = QLineEdit(cfg.pdf_output_dir, settings_group)
        self.pdf_dir_edit.setPlaceholderText(t("settings.pdf_dir_ph"))
        self.pdf_dir_edit.setClearButtonEnabled(True)
        self.pdf_dir_browse_btn = QPushButton(t("settings.pdf_browse"), settings_group)
        self.pdf_dir_browse_btn.clicked.connect(self._browse_pdf_dir)
        pdf_dir_row.addWidget(self.pdf_dir_edit, 1)
        pdf_dir_row.addWidget(self.pdf_dir_browse_btn)
        form.addRow(t("settings.pdf_dir"), pdf_dir_row)

        s_layout.addLayout(form)

        save_row = QHBoxLayout()
        self.save_settings_btn = QPushButton(t("admin.sys.save_settings"), settings_group)
        self.save_settings_btn.clicked.connect(self._save_office_settings)
        self.settings_status_lbl = QLabel("", settings_group)
        save_row.addWidget(self.save_settings_btn)
        save_row.addWidget(self.settings_status_lbl)
        save_row.addStretch(1)
        s_layout.addLayout(save_row)

        layout.addWidget(settings_group)

        # Group 2: Database & Manual Backup
        backup_group = QGroupBox(t("admin.sys.backup_group"), page)
        b_layout = QVBoxLayout(backup_group)
        b_form = QFormLayout()

        db_label = QLabel(str(self.db.db_path), backup_group)
        db_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        b_form.addRow(t("settings.local_db"), db_label)

        bkp_label = QLabel(str(self.db.backup_dir), backup_group)
        bkp_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        b_form.addRow(t("admin.sys.backup_dir"), bkp_label)

        b_layout.addLayout(b_form)

        bkp_row = QHBoxLayout()
        self.backup_now_btn = QPushButton(t("main.backup_db"), backup_group)
        self.backup_now_btn.clicked.connect(self._create_manual_backup)
        self.backup_status_lbl = QLabel("", backup_group)
        bkp_row.addWidget(self.backup_now_btn)
        bkp_row.addWidget(self.backup_status_lbl)
        bkp_row.addStretch(1)
        b_layout.addLayout(bkp_row)

        layout.addWidget(backup_group)
        layout.addStretch(1)
        return page

    def _browse_pdf_viewer(self) -> None:
        start_dir = "/usr/bin"
        cur = self.pdf_viewer_edit.text().strip()
        if cur:
            p = Path(cur).expanduser()
            if p.parent.is_dir():
                start_dir = str(p.parent)
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            t("settings.pdf_browse_title"),
            start_dir,
        )
        if chosen:
            self.pdf_viewer_edit.setText(chosen)

    def _browse_pdf_dir(self) -> None:
        cur = self.pdf_dir_edit.text().strip()
        start_dir = str(Path(cur).expanduser()) if cur and Path(cur).expanduser().is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self,
            t("settings.pdf_dir_browse_title"),
            start_dir,
        )
        if chosen:
            self.pdf_dir_edit.setText(chosen)

    def _save_office_settings(self) -> None:
        base = load_config(self._config_path)
        updated = AppConfig(
            host=base.host,
            port=base.port,
            sync_token=base.sync_token,
            timeout_seconds=self.timeout_spin.value(),
            backup_before_sync=self.backup_check.isChecked(),
            max_backups=self.max_backups_spin.value(),
            language=base.language,
            last_username=base.last_username,
            pdf_viewer=self.pdf_viewer_edit.text().strip(),
            pdf_output_dir=self.pdf_dir_edit.text().strip(),
        )
        save_config(updated, self._config_path)
        self._legacy_config = updated
        self.settings_status_lbl.setText(t("main.settings_saved"))
        self.config_saved.emit(updated)

    def _create_manual_backup(self) -> None:
        try:
            path = self.db.create_backup(max_backups=self.max_backups_spin.value())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, t("main.backup_failed_title"), str(exc))
            return
        status_txt = t("main.backup_saved_status", name=path.name)
        self.backup_status_lbl.setText(status_txt)
        self.backup_created.emit(status_txt)
        QMessageBox.information(
            self, t("main.backup_created_title"), t("main.backup_created_msg", path=path)
        )
