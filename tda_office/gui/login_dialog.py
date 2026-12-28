"""First-run Admin setup and Login / Switch User dialogs (with inline Language selector)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from tda_office.core.config import load_config, save_config
from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import set_language, t
from tda_office.core.models import UserAccount


def _populate_language_combo(combo: QComboBox, current_pref: str) -> None:
    combo.blockSignals(True)
    combo.clear()
    combo.addItem(t("lang.auto"), "auto")
    combo.addItem(t("lang.de"), "de")
    combo.addItem(t("lang.en"), "en")
    idx = combo.findData(current_pref)
    combo.setCurrentIndex(idx if idx >= 0 else 0)
    combo.blockSignals(False)


class AdminSetupDialog(QDialog):
    """First-run wizard to create the pure ADMIN superuser account."""

    def __init__(self, db: TdaDatabase, config_path: Path | None = None, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.config_path = config_path
        self.created_admin: UserAccount | None = None
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)

        # Language row at top-right
        lang_row = QHBoxLayout()
        lang_row.addStretch(1)
        self.lang_label = QLabel()
        self.lang_combo = QComboBox()
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        lang_row.addWidget(self.lang_label)
        lang_row.addWidget(self.lang_combo)
        layout.addLayout(lang_row)

        self.intro_label = QLabel()
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)

        form = QFormLayout()
        self.username_lbl = QLabel()
        self.password_lbl = QLabel()
        self.confirm_lbl = QLabel()

        self.username_edit = QLineEdit("admin")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.confirm_edit = QLineEdit()
        self.confirm_edit.setEchoMode(QLineEdit.EchoMode.Password)

        form.addRow(self.username_lbl, self.username_edit)
        form.addRow(self.password_lbl, self.password_edit)
        form.addRow(self.confirm_lbl, self.confirm_edit)
        layout.addLayout(form)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self._on_create)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        cfg = load_config(self.config_path)
        _populate_language_combo(self.lang_combo, cfg.language)
        self._retranslate()
        self.password_edit.setFocus()

    def _on_language_changed(self) -> None:
        pref = str(self.lang_combo.currentData() or "auto")
        cfg = load_config(self.config_path)
        cfg.language = pref
        save_config(cfg, self.config_path)
        set_language(pref)
        _populate_language_combo(self.lang_combo, pref)
        self._retranslate()

    def _retranslate(self) -> None:
        self.setWindowTitle(t("setup.title"))
        self.lang_label.setText(t("common.language"))
        self.intro_label.setText(t("setup.intro"))
        self.username_lbl.setText(t("setup.username"))
        self.password_lbl.setText(t("setup.password"))
        self.confirm_lbl.setText(t("setup.confirm"))
        self.password_edit.setPlaceholderText(t("setup.password_ph"))
        self.confirm_edit.setPlaceholderText(t("setup.confirm_ph"))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t("setup.create_btn"))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))

    def _on_create(self) -> None:
        username = self.username_edit.text().strip()
        pw = self.password_edit.text()
        confirm = self.confirm_edit.text()
        if not username:
            QMessageBox.warning(self, t("setup.missing_user_title"), t("setup.missing_user_msg"))
            return
        if len(pw) < 4:
            QMessageBox.warning(self, t("setup.weak_pw_title"), t("setup.weak_pw_msg"))
            return
        if pw != confirm:
            QMessageBox.warning(self, t("setup.mismatch_title"), t("setup.mismatch_msg"))
            return
        try:
            self.created_admin = self.db.create_user(
                username=username,
                password=pw,
                role="ADMIN",
                employee_uuid=None,
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, t("setup.failed_title"), str(exc))
            return
        self.accept()


class LoginDialog(QDialog):
    """User login / switch-user dialog with inline language selector."""

    def __init__(self, db: TdaDatabase, config_path: Path | None = None, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.config_path = config_path
        self.authenticated_user: UserAccount | None = None
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)

        lang_row = QHBoxLayout()
        lang_row.addStretch(1)
        self.lang_label = QLabel()
        self.lang_combo = QComboBox()
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        lang_row.addWidget(self.lang_label)
        lang_row.addWidget(self.lang_combo)
        layout.addLayout(lang_row)

        self.header_label = QLabel()
        self.header_label.setWordWrap(True)
        layout.addWidget(self.header_label)

        form = QFormLayout()
        self.account_lbl = QLabel()
        self.password_lbl = QLabel()
        self.user_combo = QComboBox()

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.returnPressed.connect(self._on_login)

        form.addRow(self.account_lbl, self.user_combo)
        form.addRow(self.password_lbl, self.password_edit)
        layout.addLayout(form)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #d9534f;")
        layout.addWidget(self.error_label)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self._on_login)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        cfg = load_config(self.config_path)
        self._preferred_username = cfg.last_username.strip()
        _populate_language_combo(self.lang_combo, cfg.language)
        self._retranslate()
        self.password_edit.setFocus()

    def _populate_users(self) -> None:
        current_user = str(self.user_combo.currentData() or "").strip() or self._preferred_username
        self.user_combo.clear()
        employees = {e.uuid: e for e in self.db.list_employees(include_inactive=True)}
        for user in self.db.list_users(include_inactive=False):
            if user.is_admin:
                label = f"{user.username}  ({t('login.admin_tag')})"
            else:
                emp = employees.get(user.employee_uuid or "")
                emp_txt = emp.display_name if emp else t("common.unassigned")
                label = f"{user.username}  —  {emp_txt}"
            self.user_combo.addItem(label, user.username)
        if current_user:
            target = current_user.lower()
            for i in range(self.user_combo.count()):
                if str(self.user_combo.itemData(i) or "").strip().lower() == target:
                    self.user_combo.setCurrentIndex(i)
                    break

    def _on_language_changed(self) -> None:
        pref = str(self.lang_combo.currentData() or "auto")
        cfg = load_config(self.config_path)
        cfg.language = pref
        save_config(cfg, self.config_path)
        set_language(pref)
        _populate_language_combo(self.lang_combo, pref)
        self._retranslate()

    def _retranslate(self) -> None:
        self.setWindowTitle(t("login.title"))
        self.lang_label.setText(t("common.language"))
        self.header_label.setText(t("login.intro"))
        self.account_lbl.setText(t("login.account"))
        self.password_lbl.setText(t("login.password"))
        self.password_edit.setPlaceholderText(t("login.password_ph"))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t("login.signin_btn"))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        self._populate_users()

    def _on_login(self) -> None:
        username = str(self.user_combo.currentData() or "").strip()
        password = self.password_edit.text()
        if not username:
            self.error_label.setText(t("login.no_accounts"))
            return
        user = self.db.authenticate_user(username, password)
        if user is None:
            self.error_label.setText(t("login.invalid_pw"))
            self.password_edit.selectAll()
            self.password_edit.setFocus()
            return
        cfg = load_config(self.config_path)
        cfg.last_username = user.username
        save_config(cfg, self.config_path)
        self.authenticated_user = user
        self.accept()
