"""Main window for TDA-Office with Admin/Driver roles, live status icon, and live EN/DE switching."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from tda_office import __app_name__, __version__
from tda_office.core.config import AppConfig, load_config, save_config
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import set_language, t
from tda_office.core.models import (
    CombinedDeviceSyncResult,
    Employee,
    PairedDevice,
    PingInfo,
    UserAccount,
)
from tda_office.gui.admin_view import AdminView
from tda_office.gui.contacts_view import ContactsView
from tda_office.gui.efficiency_view import EfficiencyView
from tda_office.gui.login_dialog import LoginDialog
from tda_office.gui.preorders_view import PreOrdersView
from tda_office.gui.shifts_view import ShiftsView
from tda_office.gui.templates_view import TemplatesView
from tda_office.gui.workers import DeviceDirectorySyncWorker, DeviceStatusWorker


def _make_dot_pixmap(color_hex: str, size: int = 12) -> QPixmap:
    """Render a crisp antialiased status dot for light & dark KDE themes."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return pm


class ConnectionStatusWidget(QWidget):
    """Compact live icon + label showing whether the driver's assigned device is connected."""

    clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(6)

        self.dot_label = QLabel(self)
        self.text_label = QLabel(self)
        layout.addWidget(self.dot_label)
        layout.addWidget(self.text_label)

        self.set_state("offline", t("main.conn.none"), t("main.conn.none_tip"))

    def set_state(self, state: str, text: str, tooltip: str = "") -> None:
        colors = {
            "online": "#2e9f63",
            "checking": "#e09f3e",
            "offline": "#8b949e",
            "disabled": "#d9534f",
        }
        self.dot_label.setPixmap(_make_dot_pixmap(colors.get(state, "#8b949e"), 12))
        self.text_label.setText(text)
        self.setToolTip(tooltip or text)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ChangePasswordDialog(QDialog):
    """Self-service password change dialog for the currently signed-in user."""

    def __init__(self, db: TdaDatabase, user: UserAccount, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.user = user
        self.setWindowTitle(t("account.pw.title"))
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.current_pw_edit = QLineEdit(self)
        self.current_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.new_pw_edit = QLineEdit(self)
        self.new_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm_pw_edit = QLineEdit(self)
        self.confirm_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)

        form.addRow(t("account.pw.current"), self.current_pw_edit)
        form.addRow(t("account.pw.new"), self.new_pw_edit)
        form.addRow(t("account.pw.confirm"), self.confirm_pw_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.current_pw_edit.setFocus()

    def _on_accept(self) -> None:
        cur_pw = self.current_pw_edit.text()
        new_pw = self.new_pw_edit.text()
        confirm = self.confirm_pw_edit.text()
        if self.db.authenticate_user(self.user.username, cur_pw) is None:
            QMessageBox.warning(
                self, t("account.pw.wrong_current_title"), t("account.pw.wrong_current_msg")
            )
            self.current_pw_edit.selectAll()
            self.current_pw_edit.setFocus()
            return
        if len(new_pw) < 4:
            QMessageBox.warning(self, t("setup.weak_pw_title"), t("setup.weak_pw_msg"))
            self.new_pw_edit.setFocus()
            return
        if new_pw != confirm:
            QMessageBox.warning(self, t("setup.mismatch_title"), t("setup.mismatch_msg"))
            self.confirm_pw_edit.selectAll()
            self.confirm_pw_edit.setFocus()
            return
        self.db.update_user_password(self.user.uuid, new_pw)
        QMessageBox.information(
            self, t("account.pw.changed_title"), t("account.pw.changed_msg")
        )
        self.accept()


class AccountDialog(QDialog):
    """Compact top-right user menu dialog: Language, Change Password, and Log Out."""

    language_changed = Signal(str)

    def __init__(
        self,
        db: TdaDatabase,
        user: UserAccount,
        display_name: str,
        current_lang_pref: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.user = user
        self._display_name = display_name
        self._lang_pref = current_lang_pref
        self.logout_requested = False

        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        self.name_label = QLabel(self)
        self.name_label.setStyleSheet("font-size: 14px; font-weight: bold;")
        self.role_label = QLabel(self)
        self.role_label.setStyleSheet("color: palette(placeholderText);")
        layout.addWidget(self.name_label)
        layout.addWidget(self.role_label)

        div1 = QFrame(self)
        div1.setFrameShape(QFrame.Shape.HLine)
        div1.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(div1)

        form = QFormLayout()
        self.lang_label = QLabel(self)
        self.lang_combo = QComboBox(self)
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        form.addRow(self.lang_label, self.lang_combo)

        self.pw_label = QLabel(self)
        self.change_pw_btn = QPushButton(self)
        self.change_pw_btn.clicked.connect(self._open_change_password)
        form.addRow(self.pw_label, self.change_pw_btn)
        layout.addLayout(form)

        div2 = QFrame(self)
        div2.setFrameShape(QFrame.Shape.HLine)
        div2.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(div2)

        btn_row = QHBoxLayout()
        self.logout_btn = QPushButton(self)
        self.logout_btn.clicked.connect(self._on_logout)
        self.close_btn = QPushButton(self)
        self.close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.logout_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

        self._apply_texts()

    def _populate_lang_combo(self) -> None:
        self.lang_combo.blockSignals(True)
        self.lang_combo.clear()
        self.lang_combo.addItem(t("lang.auto"), "auto")
        self.lang_combo.addItem(t("lang.de"), "de")
        self.lang_combo.addItem(t("lang.en"), "en")
        idx = self.lang_combo.findData(self._lang_pref)
        self.lang_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.lang_combo.blockSignals(False)

    def _apply_texts(self) -> None:
        self.setWindowTitle(t("account.title"))
        self.name_label.setText(self._display_name)
        role_txt = t("login.admin_tag") if self.user.is_admin else t("account.role_driver")
        self.role_label.setText(f"{self.user.username}  ·  {role_txt}")
        self.lang_label.setText(t("common.language"))
        self._populate_lang_combo()
        self.pw_label.setText(t("account.password_row"))
        self.change_pw_btn.setText(t("account.change_password"))
        self.logout_btn.setText(t("account.logout"))
        self.close_btn.setText(t("common.close"))

    def _on_language_changed(self) -> None:
        pref = str(self.lang_combo.currentData() or "auto")
        if pref == self._lang_pref:
            return
        self._lang_pref = pref
        self.language_changed.emit(pref)
        self._apply_texts()

    def _open_change_password(self) -> None:
        dlg = ChangePasswordDialog(self.db, self.user, parent=self)
        dlg.exec()

    def _on_logout(self) -> None:
        self.logout_requested = True
        self.accept()


class MainWindow(QMainWindow):
    """Role-aware desktop window for pure ADMIN superuser and DRIVER accounts."""

    _POLL_INTERVAL_MS = 8000

    def __init__(
        self,
        current_user: UserAccount,
        db: TdaDatabase | None = None,
        config_path: Path | None = None,
        enable_live_monitor: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.db = db or TdaDatabase()
        self.config_path = config_path
        self.config: AppConfig = load_config(self.config_path)
        self.current_user: UserAccount = current_user
        self._enable_live_monitor = enable_live_monitor

        self._sync_worker: DeviceDirectorySyncWorker | None = None
        self._status_worker: DeviceStatusWorker | None = None
        self._offline_ticks = 0
        self._device_online = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self._POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_assigned_device)

        self.resize(1100, 690)
        self._toolbar: QToolBar | None = None
        self.connection_badge: ConnectionStatusWidget | None = None
        self.sync_action: QAction | None = None
        self.admin_view: AdminView | None = None
        self.account_btn: QToolButton | None = None

        self._build_statusbar()
        self._apply_session_ui()

    def _current_employee(self) -> Employee | None:
        if self.current_user.is_admin or not self.current_user.employee_uuid:
            return None
        return self.db.get_employee(self.current_user.employee_uuid)

    def _current_device(self) -> PairedDevice | None:
        if self.current_user.is_admin or not self.current_user.employee_uuid:
            return None
        return self.db.get_device_for_employee(self.current_user.employee_uuid)

    def _user_button_label(self) -> str:
        if self.current_user.is_admin:
            return f"{self.current_user.username} ({t('login.admin_tag')})"
        emp = self._current_employee()
        if emp is not None:
            full = " ".join(p for p in (emp.first_name.strip(), emp.last_name.strip()) if p)
            if full:
                return full
        return self.current_user.username

    def _build_statusbar(self) -> None:
        self.session_status = QLabel("")
        self.statusBar().addPermanentWidget(self.session_status)

    def _apply_session_ui(
        self,
        keep_tab_index: int | None = None,
        keep_admin_subtab: int | None = None,
    ) -> None:
        self._poll_timer.stop()
        self._offline_ticks = 0
        self._device_online = False

        if self._toolbar is not None:
            self.removeToolBar(self._toolbar)
            self._toolbar.deleteLater()
            self._toolbar = None

        role_tag = t("login.admin_tag") if self.current_user.is_admin else self.current_user.username
        self.setWindowTitle(f"{__app_name__} v{__version__} — {role_tag}")

        self._build_toolbar()
        self._build_tabs()
        if keep_tab_index is not None and 0 <= keep_tab_index < self.tabs.count():
            self.tabs.setCurrentIndex(keep_tab_index)
        if (
            keep_admin_subtab is not None
            and self.admin_view is not None
            and 0 <= keep_admin_subtab < self.admin_view.subtabs.count()
        ):
            self.admin_view.subtabs.setCurrentIndex(keep_admin_subtab)
        self._refresh_status_indicators()

        if not self.current_user.is_admin and self._enable_live_monitor:
            self._poll_assigned_device(allow_lan_scan=False)
            self._poll_timer.start()

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main Toolbar", self)
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.addToolBar(toolbar)
        self._toolbar = toolbar
        self.sync_action = None
        self.connection_badge = None
        self.account_btn = None

        if not self.current_user.is_admin:
            self.sync_action = QAction(t("main.sync_my_device"), self)
            self.sync_action.setShortcut(QKeySequence("Ctrl+R"))
            self.sync_action.setStatusTip(t("main.sync_tip"))
            self.sync_action.triggered.connect(self.start_directory_sync)
            toolbar.addAction(self.sync_action)

        spacer = QWidget(toolbar)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)

        if not self.current_user.is_admin:
            self.connection_badge = ConnectionStatusWidget(toolbar)
            self.connection_badge.clicked.connect(
                lambda: self._poll_assigned_device(allow_lan_scan=True)
            )
            toolbar.addWidget(self.connection_badge)
            toolbar.addSeparator()

        self.account_btn = QToolButton(toolbar)
        self.account_btn.setAutoRaise(True)
        self.account_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.account_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        user_icon = QIcon.fromTheme("user-identity")
        if not user_icon.isNull():
            self.account_btn.setIcon(user_icon)
        self.account_btn.setText(self._user_button_label())
        self.account_btn.setToolTip(t("account.button_tip"))
        self.account_btn.clicked.connect(self.open_account_dialog)
        toolbar.addWidget(self.account_btn)

    def apply_language(self, pref: str) -> None:
        if pref == self.config.language:
            return
        current_tab = self.tabs.currentIndex() if hasattr(self, "tabs") else 0
        admin_subtab = (
            self.admin_view.subtabs.currentIndex() if self.admin_view is not None else None
        )
        self.config.language = pref
        save_config(self.config, self.config_path)
        set_language(pref)
        self._apply_session_ui(keep_tab_index=current_tab, keep_admin_subtab=admin_subtab)

    def open_account_dialog(self) -> None:
        dlg = AccountDialog(
            db=self.db,
            user=self.current_user,
            display_name=self._user_button_label(),
            current_lang_pref=self.config.language,
            parent=self,
        )
        dlg.language_changed.connect(self.apply_language)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.logout_requested:
            self.switch_user()

    def _on_admin_config_saved(self, new_config: AppConfig) -> None:
        self.config = new_config
        self.statusBar().showMessage(t("main.settings_saved"), 4000)

    def _build_tabs(self) -> None:
        self.tabs = QTabWidget(self)
        self.admin_view = None

        self.contacts_view = ContactsView(self.db, self)
        self.templates_view = TemplatesView(self.db, self)
        self.preorders_view = PreOrdersView(
            self.db, self.current_user, config_path=self.config_path, parent=self
        )
        self.shifts_view = ShiftsView(
            self.db, self.current_user, config_path=self.config_path, parent=self
        )
        self.efficiency_view = EfficiencyView(self.db, self.current_user, self)

        if self.current_user.is_admin:
            self.admin_view = AdminView(
                self.db,
                legacy_config=self.config,
                config_path=self.config_path,
                parent=self,
            )
            self.admin_view.data_changed.connect(self.preorders_view.refresh)
            self.admin_view.data_changed.connect(self.shifts_view.refresh)
            self.admin_view.data_changed.connect(self.efficiency_view.refresh)
            self.admin_view.config_saved.connect(self._on_admin_config_saved)
            self.admin_view.backup_created.connect(
                lambda msg: self.statusBar().showMessage(msg, 5000)
            )
            self.tabs.addTab(self.admin_view, t("main.tab.admin"))
            self.tabs.addTab(self.shifts_view, t("main.tab.shifts_admin"))
            self.tabs.addTab(self.efficiency_view, t("main.tab.efficiency"))
            self.tabs.addTab(self.preorders_view, t("main.tab.preorders"))
            self.tabs.addTab(self.contacts_view, t("main.tab.contacts_shared"))
            self.tabs.addTab(self.templates_view, t("main.tab.templates_shared"))
        else:
            self.tabs.addTab(self.shifts_view, t("main.tab.shifts_driver"))
            self.tabs.addTab(self.efficiency_view, t("main.tab.efficiency"))
            self.tabs.addTab(self.preorders_view, t("main.tab.preorders"))
            self.tabs.addTab(self.contacts_view, t("main.tab.contacts"))
            self.tabs.addTab(self.templates_view, t("main.tab.templates"))

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.setCentralWidget(self.tabs)

    def _on_tab_changed(self, index: int) -> None:
        if hasattr(self, "efficiency_view") and self.tabs.widget(index) is self.efficiency_view:
            self.efficiency_view.refresh()

    def _build_shifts_placeholder(self, is_admin: bool) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.addStretch(1)
        if is_admin:
            text = t("main.shifts_placeholder_admin")
        else:
            emp = self._current_employee()
            who = emp.display_name if emp else self.current_user.username
            text = t("main.shifts_placeholder_driver", who=who)
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label)
        layout.addStretch(1)
        return page

    def _refresh_status_indicators(self) -> None:
        if self.current_user.is_admin:
            emps = len(self.db.list_employees(include_inactive=False))
            devs = len(self.db.list_devices())
            self.session_status.setText(
                t("main.status.admin_summary", user=self.current_user.username, emps=emps, devs=devs)
            )
            self.statusBar().showMessage(t("main.status.admin_ready"))
            return

        emp = self._current_employee()
        dev = self._current_device()
        who = emp.display_name if emp else self.current_user.username
        self.session_status.setText(
            t("main.status.driver_label", who=who, user=self.current_user.username)
        )

        if self.sync_action is not None:
            self.sync_action.setEnabled(dev is not None and dev.is_allowed)

        if self.connection_badge is not None:
            if dev is None:
                self.connection_badge.set_state("offline", t("main.conn.none"), t("main.conn.none_tip"))
            elif not dev.is_allowed:
                self.connection_badge.set_state(
                    "disabled",
                    t("main.conn.disabled", label=dev.label),
                    t("main.conn.disabled_tip"),
                )
            elif not self._device_online:
                self.connection_badge.set_state(
                    "checking" if self._enable_live_monitor else "offline",
                    t("main.conn.checking", label=dev.label)
                    if self._enable_live_monitor
                    else t("main.conn.offline", label=dev.label),
                    t("main.conn.check_tip", host=dev.last_host, port=dev.port),
                )

        if dev and dev.last_directory_sync_at > 0:
            when = datetime.fromtimestamp(dev.last_directory_sync_at / 1000.0).strftime("%d.%m.%Y %H:%M")
            self.statusBar().showMessage(t("main.status.last_sync", label=dev.label, when=when))
        elif dev:
            self.statusBar().showMessage(
                t("main.status.assigned_dev", label=dev.label, host=dev.last_host, port=dev.port)
            )
        else:
            self.statusBar().showMessage(t("main.status.no_device"))

    def _poll_assigned_device(self, allow_lan_scan: bool = False) -> None:
        if self.current_user.is_admin:
            return
        if self._status_worker and self._status_worker.isRunning():
            return
        dev = self._current_device()
        if dev is None or not dev.is_allowed:
            return

        scan_now = allow_lan_scan or (
            not self._device_online and self._offline_ticks > 0 and self._offline_ticks % 4 == 0
        )
        self._status_worker = DeviceStatusWorker(
            device_uuid=dev.uuid,
            db_path=self.db.db_path,
            backup_dir=self.db.backup_dir,
            allow_lan_scan=scan_now,
            parent=self,
        )
        self._status_worker.checked.connect(self._on_device_status_checked)
        self._status_worker.start()

    def _on_device_status_checked(
        self, device_uuid: str, online: bool, ping_info: PingInfo | None, detail: str
    ) -> None:
        dev = self._current_device()
        if dev is None or dev.uuid != device_uuid or self.connection_badge is None:
            return
        self._device_online = online
        if online:
            self._offline_ticks = 0
            ver = f" v{ping_info.app_version}" if ping_info and ping_info.app_version else ""
            self.connection_badge.set_state(
                "online",
                t("main.conn.online", label=dev.label),
                t("main.conn.online_tip", ver=ver, host=dev.last_host, port=dev.port),
            )
        else:
            self._offline_ticks += 1
            state = "disabled" if not dev.is_allowed else "offline"
            self.connection_badge.set_state(
                state,
                t("main.conn.offline", label=dev.label),
                t("main.conn.offline_tip", host=dev.last_host, port=dev.port, detail=detail),
            )

    def switch_user(self) -> None:
        self._poll_timer.stop()
        dlg = LoginDialog(self.db, config_path=self.config_path, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.authenticated_user is not None:
            self.config = load_config(self.config_path)
            self.current_user = dlg.authenticated_user
            self._apply_session_ui()
        else:
            # Refresh in case user switched language inside LoginDialog then cancelled
            self.config = load_config(self.config_path)
            self._apply_session_ui(keep_tab_index=self.tabs.currentIndex())

    def start_directory_sync(self) -> None:
        if self.current_user.is_admin:
            return
        if self._sync_worker and self._sync_worker.isRunning():
            return
        dev = self._current_device()
        if dev is None:
            QMessageBox.information(self, t("main.no_device_title"), t("main.no_device_msg"))
            return
        if not dev.is_allowed:
            QMessageBox.warning(
                self, t("main.dev_disabled_title"), t("main.dev_disabled_msg", label=dev.label)
            )
            return

        if self.sync_action is not None:
            self.sync_action.setEnabled(False)
        self.statusBar().showMessage(t("main.syncing_status", label=dev.label, url=dev.base_url))

        self._sync_worker = DeviceDirectorySyncWorker(
            device_uuid=dev.uuid,
            config=self.config,
            db_path=self.db.db_path,
            backup_dir=self.db.backup_dir,
            parent=self,
        )
        self._sync_worker.succeeded.connect(self._on_sync_succeeded)
        self._sync_worker.failed.connect(self._on_sync_failed)
        self._sync_worker.start()

    def _on_sync_succeeded(self, result: CombinedDeviceSyncResult) -> None:
        if self.sync_action is not None:
            self.sync_action.setEnabled(True)
        self._device_online = True
        self.contacts_view.refresh()
        self.templates_view.refresh()
        self.preorders_view.refresh()
        self.shifts_view.refresh()
        self.efficiency_view.refresh()
        self._refresh_status_indicators()
        self._poll_assigned_device(allow_lan_scan=False)

        d = result.directory
        p = result.preorders
        s = result.shifts
        sent_total = d.addresses_sent + d.templates_sent + p.preorders_sent
        recv_total = (
            d.addresses_applied_locally
            + d.templates_applied_locally
            + p.preorders_applied_locally
            + s.shifts_imported
            + s.shifts_updated
        )

        lines = [
            t("main.sync_line_contacts", sent=d.addresses_sent, recv=d.addresses_applied_locally),
            t("main.sync_line_templates", sent=d.templates_sent, recv=d.templates_applied_locally),
        ]
        if p.supported:
            lines.append(
                t("main.sync_line_preorders", sent=p.preorders_sent, recv=p.preorders_applied_locally)
            )
        else:
            lines.append(t("main.sync_line_preorders_skipped"))

        if s.supported:
            skipped_str = (
                t("main.sync_line_shifts_skipped_edit", n=s.shifts_skipped_edited)
                if s.shifts_skipped_edited > 0
                else ""
            )
            lines.append(
                t(
                    "main.sync_line_shifts",
                    imp=s.shifts_imported,
                    upd=s.shifts_updated,
                    skipped=skipped_str,
                )
            )
        else:
            lines.append(t("main.sync_line_shifts_unsupported"))

        self.statusBar().showMessage(
            t("main.sync_complete_bar", sent=sent_total, recv=recv_total), 8000
        )
        QMessageBox.information(self, t("main.sync_complete_title"), "\n".join(lines))

    def _on_sync_failed(self, error_text: str) -> None:
        if self.sync_action is not None:
            self.sync_action.setEnabled(True)
        self._device_online = False
        self.statusBar().showMessage(t("main.sync_failed_bar"), 5000)
        QMessageBox.warning(self, t("main.sync_failed_title"), error_text)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._poll_timer.stop()
        if self._status_worker and self._status_worker.isRunning():
            self._status_worker.wait(1500)
        if self._sync_worker and self._sync_worker.isRunning():
            self._sync_worker.wait(1500)
        super().closeEvent(event)
