"""Background QThread workers for non-blocking LAN sync operations."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal

from tda_office.core.config import AppConfig
from tda_office.core.database import TdaDatabase
from tda_office.core.models import PairedDevice, SyncError
from tda_office.core.sync_client import (
    TdaSyncClient,
    check_device_online,
    discover_td_assist,
)


class TestConnectionWorker(QThread):
    """Tests GET /api/v1/ping and GET /api/v1/profile off the UI thread."""

    succeeded = Signal(object, object)  # PingInfo, ProfileInfo
    failed = Signal(str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = config

    def run(self) -> None:
        try:
            client = TdaSyncClient(self._config)
            ping_info, profile = client.test_connection()
            self.succeeded.emit(ping_info, profile)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class DirectorySyncWorker(QThread):
    """Runs two-way Contacts & Ride Templates sync off the UI thread."""

    succeeded = Signal(object)  # DirectorySyncResult
    failed = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        db_path: Path,
        backup_dir: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._db_path = db_path
        self._backup_dir = backup_dir

    def run(self) -> None:
        try:
            db = TdaDatabase(db_path=self._db_path, backup_dir=self._backup_dir)
            client = TdaSyncClient(self._config)
            result = client.sync_directory(db)
            self.succeeded.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class DiscoverWorker(QThread):
    """Broadcasts on local Wi-Fi (UDP 8081) to find TD-Assist phones."""

    succeeded = Signal(list)  # list[DiscoveredDevice]
    failed = Signal(str)

    def __init__(self, timeout_seconds: float = 2.0, parent=None) -> None:
        super().__init__(parent)
        self._timeout = timeout_seconds

    def run(self) -> None:
        try:
            devices = discover_td_assist(timeout_seconds=self._timeout)
            self.succeeded.emit(devices)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class PairWorker(QThread):
    """Auto-discovers phone (if host empty) and calls POST /api/v1/pair."""

    succeeded = Signal(object)  # PairResult
    failed = Signal(str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = config

    def run(self) -> None:
        try:
            cfg = AppConfig(
                host=self._config.host.strip(),
                port=int(self._config.port),
                sync_token=self._config.sync_token.strip(),
                timeout_seconds=self._config.timeout_seconds,
                backup_before_sync=self._config.backup_before_sync,
                max_backups=self._config.max_backups,
            )
            if not cfg.host:
                devices = discover_td_assist(timeout_seconds=2.5)
                if not devices:
                    raise SyncError(
                        "No TD-Assist phone found automatically on Wi-Fi. "
                        "Make sure Office Sync is running, or enter the phone IP manually."
                    )
                chosen = devices[0]
                cfg.host = chosen.host
                cfg.port = chosen.http_port

            client = TdaSyncClient(cfg)
            result = client.pair()
            self.succeeded.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class DeviceDirectorySyncWorker(QThread):
    """Runs per-device two-way Directory + Pre-Orders sync off the UI thread."""

    succeeded = Signal(object)  # CombinedDeviceSyncResult
    failed = Signal(str)

    def __init__(
        self,
        device_uuid: str,
        config: AppConfig,
        db_path: Path,
        backup_dir: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._device_uuid = device_uuid
        self._config = config
        self._db_path = db_path
        self._backup_dir = backup_dir

    def run(self) -> None:
        try:
            db = TdaDatabase(db_path=self._db_path, backup_dir=self._backup_dir)
            device = db.get_device(self._device_uuid)
            if device is None:
                raise SyncError("Assigned device no longer exists.")
            client = TdaSyncClient.from_device(
                device,
                timeout_seconds=self._config.timeout_seconds,
                backup_before_sync=self._config.backup_before_sync,
                max_backups=self._config.max_backups,
            )
            result = client.sync_all_for_device(db, device)
            self.succeeded.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class DeviceStatusWorker(QThread):
    """Quiet background ping/re-discovery check for the Live Device Connection Indicator."""

    checked = Signal(str, bool, object, str)  # device_uuid, online, PingInfo|None, detail

    def __init__(
        self,
        device_uuid: str,
        db_path: Path,
        backup_dir: Path,
        allow_lan_scan: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._device_uuid = device_uuid
        self._db_path = db_path
        self._backup_dir = backup_dir
        self._allow_lan_scan = allow_lan_scan

    def run(self) -> None:
        try:
            db = TdaDatabase(db_path=self._db_path, backup_dir=self._backup_dir)
            device = db.get_device(self._device_uuid)
            if device is None:
                self.checked.emit(self._device_uuid, False, None, "Device removed")
                return
            online, ping_info, detail = check_device_online(
                db, device, allow_lan_scan=self._allow_lan_scan
            )
            self.checked.emit(self._device_uuid, online, ping_info, detail)
        except Exception as exc:  # noqa: BLE001
            self.checked.emit(self._device_uuid, False, None, str(exc))
