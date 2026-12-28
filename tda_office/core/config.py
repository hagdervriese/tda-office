"""XDG-compliant configuration and directory layout (immutable-OS & AppImage safe)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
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
    last_username: str = ""
    pdf_viewer: str = ""  # Custom PDF viewer executable/command (empty = system default)
    pdf_output_dir: str = ""  # Default directory for saving exported PDFs (empty = ~/Documents)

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
            last_username=str(raw.get("last_username") or ""),
            pdf_viewer=str(raw.get("pdf_viewer") or ""),
            pdf_output_dir=str(raw.get("pdf_output_dir") or ""),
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


def resolve_pdf_output_dir(pdf_output_dir: str = "") -> Path:
    """Return configured PDF output directory if valid, else ~/Documents or ~."""
    raw = pdf_output_dir.strip()
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            return candidate
    docs_dir = Path.home() / "Documents"
    return docs_dir if docs_dir.is_dir() else Path.home()


def build_clean_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a child process environment stripped of PyInstaller / AppImage overrides.

    Launching external desktop apps (like Okular, Firefox, or xdg-open) from inside a
    frozen PyInstaller AppImage can otherwise fail silently due to bundled Qt / libc libs.
    """
    env = dict(os.environ if base_env is None else base_env)
    meipass = getattr(sys, "_MEIPASS", None)
    appdir = env.get("APPDIR", "")

    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    elif "LD_LIBRARY_PATH" in env:
        kept = [
            p
            for p in env["LD_LIBRARY_PATH"].split(os.pathsep)
            if p
            and (not meipass or not p.startswith(str(meipass)))
            and (not appdir or not p.startswith(appdir))
            and "/.mount_" not in p
        ]
        if kept:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(kept)
        else:
            env.pop("LD_LIBRARY_PATH", None)

    for var in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "PYTHONHOME", "PYTHONPATH"):
        val = env.get(var, "")
        if val and (
            (meipass and str(meipass) in val)
            or (appdir and appdir in val)
            or "/.mount_" in val
        ):
            env.pop(var, None)

    return env


def resolve_pdf_viewer_command(pdf_path: Path, pdf_viewer: str = "") -> list[str]:
    """Build the argv list for opening `pdf_path` with a configured viewer or system default."""
    viewer = pdf_viewer.strip()
    target = str(pdf_path)
    if viewer:
        direct_path = Path(viewer).expanduser()
        if direct_path.is_file():
            return [str(direct_path), target]
        parts = shlex.split(viewer)
        if parts:
            parts[0] = str(Path(parts[0]).expanduser()) if parts[0].startswith("~") else parts[0]
            return [*parts, target]
    xdg = shutil.which("xdg-open")
    if xdg:
        return [xdg, target]
    return ["xdg-open", target]


def open_pdf_file(pdf_path: Path, pdf_viewer: str = "") -> tuple[bool, str]:
    """Open `pdf_path` using the configured custom PDF viewer or system default.

    Returns `(True, "")` on success or `(False, error_message)` on failure.
    """
    try:
        argv = resolve_pdf_viewer_command(pdf_path, pdf_viewer)
        env = build_clean_subprocess_env()
        subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, ""
    except (OSError, ValueError) as exc:
        return False, str(exc)
