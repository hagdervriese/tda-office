"""XDG-compliant configuration and directory layout (immutable-OS & AppImage safe)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from tda_office import __app_id__


def xdg_config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / __app_id__


def xdg_data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / __app_id__


def xdg_cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / __app_id__


def default_db_path() -> Path:
    return xdg_data_dir() / "tda_office.db"


def default_backup_dir() -> Path:
    return xdg_data_dir() / "backups"


def default_config_path() -> Path:
    return xdg_config_dir() / "config.json"


@dataclass
class AppConfig:
    """Persistent user connection & app preferences."""

    host: str = ""
    port: int = 8080
    sync_token: str = ""
    timeout_seconds: int = 10
    backup_before_sync: bool = True
    max_backups: int = 10
    language: str = "auto"  # "auto" | "de" | "en"

    @property
    def base_url(self) -> str:
        raw_host = self.host.strip()
        if not raw_host:
            return ""
        if raw_host.startswith(("http://", "https://")):
            return raw_host.rstrip("/")
        return f"http://{raw_host}:{int(self.port)}"

    def is_configured(self) -> bool:
        return bool(self.host.strip() and self.sync_token.strip())


def load_config(path: Path | None = None) -> AppConfig:
    cfg_path = path or default_config_path()
    if not cfg_path.is_file():
        return AppConfig()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return AppConfig()
        return AppConfig(
            host=str(raw.get("host") or ""),
            port=int(raw.get("port") or 8080),
            sync_token=str(raw.get("sync_token") or ""),
            timeout_seconds=max(2, int(raw.get("timeout_seconds") or 10)),
            backup_before_sync=bool(raw.get("backup_before_sync", True)),
            max_backups=max(1, int(raw.get("max_backups") or 10)),
            language=str(raw.get("language") or "auto"),
        )
    except (OSError, ValueError, TypeError):
        return AppConfig()


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    cfg_path = path or default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(asdict(config), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.chmod(tmp_path, 0o600)
    tmp_path.replace(cfg_path)
    return cfg_path
