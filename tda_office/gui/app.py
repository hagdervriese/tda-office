"""Qt 6 application bootstrap for TDA-Office (with Admin setup & Login flow)."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialog

from tda_office import __app_id__, __app_name__, __version__
from tda_office.core.config import load_config
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import set_language
from tda_office.gui.login_dialog import AdminSetupDialog, LoginDialog
from tda_office.gui.main_window import MainWindow


def asset_path(filename: str) -> Path:
    """Resolve bundled GUI asset path in both source tree and PyInstaller AppImage."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "tda_office" / "gui" / "assets" / filename
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parent / "assets" / filename


def run_gui(argv: list[str] | None = None) -> int:
    """Launch the native KDE Plasma / Qt 6 GUI with first-run Admin setup & Login."""
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(__app_name__)
    app.setApplicationDisplayName(__app_name__)
    app.setApplicationVersion(__version__)
    # Matches tda-office.desktop / StartupWMClass on KDE Plasma Wayland
    app.setDesktopFileName(__app_id__)

    icon_file = asset_path("tda-office.svg")
    if icon_file.is_file():
        app.setWindowIcon(QIcon(str(icon_file)))

    cfg = load_config()
    set_language(cfg.language)

    db = TdaDatabase()
    if not db.has_admin():
        setup_dlg = AdminSetupDialog(db)
        if setup_dlg.exec() != QDialog.DialogCode.Accepted or setup_dlg.created_admin is None:
            return 0
        current_user = setup_dlg.created_admin
    else:
        login_dlg = LoginDialog(db)
        if login_dlg.exec() != QDialog.DialogCode.Accepted or login_dlg.authenticated_user is None:
            return 0
        current_user = login_dlg.authenticated_user

    window = MainWindow(current_user=current_user, db=db)
    window.show()
    return app.exec()
