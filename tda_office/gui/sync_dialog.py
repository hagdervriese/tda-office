"""Connection & 1-button pairing dialog for TD-Assist LAN sync."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from tda_office.core.config import AppConfig, default_db_path
from tda_office.core.models import DiscoveredDevice, PairResult, PingInfo, ProfileInfo
from tda_office.gui.workers import DiscoverWorker, PairWorker, TestConnectionWorker


class SyncSettingsDialog(QDialog):
    """Configure TD-Assist LAN host, port, and 1-button automatic pairing."""

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TD-Assist Connection & Pairing")
        self.setMinimumWidth(500)
        self._test_worker: TestConnectionWorker | None = None
        self._pair_worker: PairWorker | None = None
        self._discover_worker: DiscoverWorker | None = None

        layout = QVBoxLayout(self)

        intro = QLabel(
            "<b>Quick Pairing:</b> Start Office Sync on your phone, tap "
            "<i>Pair Office PC</i> in TD-Assist (60-second window), then click "
            "<b>Pair Automatically</b> below. You can also enter the IP/token manually."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()

        host_row = QHBoxLayout()
        self.host_edit = QLineEdit(config.host)
        self.host_edit.setPlaceholderText("Auto-discover or e.g. 192.168.1.42")
        self.find_btn = QPushButton("Find on Wi-Fi")
        self.find_btn.setToolTip("Broadcast on local Wi-Fi (UDP 8081) to find TD-Assist")
        self.find_btn.clicked.connect(self._on_discover_clicked)
        host_row.addWidget(self.host_edit, 1)
        host_row.addWidget(self.find_btn)
        form.addRow("Phone IP / Host:", host_row)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(config.port))
        form.addRow("Port:", self.port_spin)

        token_row = QHBoxLayout()
        self.token_edit = QLineEdit(config.sync_token)
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Filled automatically when pairing")
        self.show_token_btn = QPushButton("Show")
        self.show_token_btn.setCheckable(True)
        self.show_token_btn.toggled.connect(self._toggle_token_visibility)
        token_row.addWidget(self.token_edit, 1)
        token_row.addWidget(self.show_token_btn)
        form.addRow("Pairing Token:", token_row)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(2, 60)
        self.timeout_spin.setSuffix(" s")
        self.timeout_spin.setValue(int(config.timeout_seconds))
        form.addRow("Timeout:", self.timeout_spin)

        self.backup_check = QCheckBox("Create automatic SQLite backup before each sync")
        self.backup_check.setChecked(bool(config.backup_before_sync))
        form.addRow("", self.backup_check)

        db_label = QLabel(str(default_db_path()))
        db_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("Local Database:", db_label)

        layout.addLayout(form)

        # Action row: Pair Automatically + Test Connection
        action_row = QHBoxLayout()
        self.pair_btn = QPushButton("Pair Automatically")
        self.pair_btn.setToolTip(
            "Automatically fetch the pairing token while TD-Assist's 60s pairing window is open"
        )
        self.pair_btn.clicked.connect(self._on_pair_clicked)

        self.test_btn = QPushButton("Test Connection")
        self.test_btn.clicked.connect(self._on_test_clicked)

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
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _toggle_token_visibility(self, checked: bool) -> None:
        self.token_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self.show_token_btn.setText("Hide" if checked else "Show")

    def _set_busy(self, busy: bool) -> None:
        self.pair_btn.setEnabled(not busy)
        self.test_btn.setEnabled(not busy)
        self.find_btn.setEnabled(not busy)

    def current_config(self) -> AppConfig:
        return AppConfig(
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            sync_token=self.token_edit.text().strip(),
            timeout_seconds=self.timeout_spin.value(),
            backup_before_sync=self.backup_check.isChecked(),
        )

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    def _on_discover_clicked(self) -> None:
        if self._discover_worker and self._discover_worker.isRunning():
            return
        self._set_busy(True)
        self.status_label.setText("Searching home Wi-Fi for TD-Assist…")
        self._discover_worker = DiscoverWorker(timeout_seconds=2.0, parent=self)
        self._discover_worker.succeeded.connect(self._on_discover_done)
        self._discover_worker.failed.connect(self._on_worker_failed)
        self._discover_worker.start()

    def _on_discover_done(self, devices: list[DiscoveredDevice]) -> None:
        self._set_busy(False)
        if not devices:
            self.status_label.setText(
                "No TD-Assist phone answered on Wi-Fi. "
                "Check that Office Sync is running or type the IP shown on your phone."
            )
            return
        dev = devices[0]
        self.host_edit.setText(dev.host)
        self.port_spin.setValue(int(dev.http_port))
        pair_hint = " (pairing window OPEN)" if dev.pairing_open else ""
        self.status_label.setText(
            f"Found {dev.device_name} at {dev.host}:{dev.http_port}{pair_hint}."
        )

    # ------------------------------------------------------------------
    # 1-Button Automatic Pairing
    # ------------------------------------------------------------------
    def _on_pair_clicked(self) -> None:
        if self._pair_worker and self._pair_worker.isRunning():
            return
        cfg = self.current_config()
        self._set_busy(True)
        if cfg.host:
            self.status_label.setText(f"Pairing with {cfg.base_url}…")
        else:
            self.status_label.setText("Searching Wi-Fi and pairing with TD-Assist…")
        self._pair_worker = PairWorker(cfg, self)
        self._pair_worker.succeeded.connect(self._on_pair_ok)
        self._pair_worker.failed.connect(self._on_worker_failed)
        self._pair_worker.start()

    def _on_pair_ok(self, result: PairResult) -> None:
        self._set_busy(False)
        self.host_edit.setText(result.host)
        self.port_spin.setValue(int(result.port))
        self.token_edit.setText(result.sync_token)
        who = " — ".join(p for p in (result.driver_name, result.company_name) if p)
        suffix = f" ({who})" if who else ""
        self.status_label.setText(
            f"Paired successfully with {result.host}:{result.port}{suffix}! Click Save to keep."
        )

    # ------------------------------------------------------------------
    # Test Connection
    # ------------------------------------------------------------------
    def _on_test_clicked(self) -> None:
        if self._test_worker and self._test_worker.isRunning():
            return
        cfg = self.current_config()
        self._set_busy(True)
        self.status_label.setText("Testing connection…")
        self._test_worker = TestConnectionWorker(cfg, self)
        self._test_worker.succeeded.connect(self._on_test_ok)
        self._test_worker.failed.connect(self._on_worker_failed)
        self._test_worker.start()

    def _on_test_ok(self, ping_info: PingInfo, profile: ProfileInfo) -> None:
        self._set_busy(False)
        driver = " ".join(p for p in (profile.driver_id, profile.driver_name) if p).strip()
        details = f"TD-Assist v{ping_info.app_version or '?'}"
        if driver:
            details += f" — {driver}"
        if profile.company_name:
            details += f" ({profile.company_name})"
        self.status_label.setText(f"Connected: {details}")

    def _on_worker_failed(self, error_text: str) -> None:
        self._set_busy(False)
        self.status_label.setText(f"Failed: {error_text}")
