"""Contacts (Addresses) management view and edit dialog."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.database import TdaDatabase
from tda_office.core.i18n import t
from tda_office.core.models import Address


def _format_epoch_ms(ms: int) -> str:
    if ms <= 0:
        return "—"
    try:
        return datetime.fromtimestamp(ms / 1000.0).strftime("%d.%m.%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return "—"


class ContactDialog(QDialog):
    """Add or edit a single Contact (Address)."""

    def __init__(self, address: Address | None = None, parent=None) -> None:
        super().__init__(parent)
        self._address = address or Address()
        self.setWindowTitle(t("contacts.dlg.edit") if address else t("contacts.dlg.new"))
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.last_name_edit = QLineEdit(self._address.last_name)
        self.first_name_edit = QLineEdit(self._address.first_name)
        self.street_edit = QLineEdit(self._address.street)
        self.house_number_edit = QLineEdit(self._address.house_number)
        self.postal_code_edit = QLineEdit(self._address.postal_code)
        self.city_edit = QLineEdit(self._address.city)

        form.addRow(f"{t('contacts.col.last_name')}:", self.last_name_edit)
        form.addRow(f"{t('contacts.col.first_name')}:", self.first_name_edit)
        form.addRow(f"{t('contacts.col.street')}:", self.street_edit)
        form.addRow(f"{t('contacts.col.no')}:", self.house_number_edit)
        form.addRow(f"{t('contacts.col.postal')}:", self.postal_code_edit)
        form.addRow(f"{t('contacts.col.city')}:", self.city_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.last_name_edit.setFocus()

    def _on_accept(self) -> None:
        has_any = any(
            field.text().strip()
            for field in (
                self.last_name_edit,
                self.first_name_edit,
                self.street_edit,
                self.city_edit,
            )
        )
        if not has_any:
            QMessageBox.warning(
                self,
                t("contacts.dlg.missing_title"),
                t("contacts.dlg.missing_msg"),
            )
            return
        self.accept()

    def build_address(self) -> Address:
        return Address(
            uuid=self._address.uuid,
            first_name=self.first_name_edit.text().strip(),
            last_name=self.last_name_edit.text().strip(),
            postal_code=self.postal_code_edit.text().strip(),
            city=self.city_edit.text().strip(),
            street=self.street_edit.text().strip(),
            house_number=self.house_number_edit.text().strip(),
            last_selected_date=self._address.last_selected_date,
            updated_at=self._address.updated_at,
            deleted_at=None,
        )


class ContactsView(QWidget):
    """Searchable table for viewing, adding, editing, and deleting Contacts."""

    data_changed = Signal()

    _HEADERS = ("Last Name", "First Name", "Street", "No.", "Postal Code", "City", "Last Used")

    def __init__(self, db: TdaDatabase, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._items: list[Address] = []

        layout = QVBoxLayout(self)

        # Toolbar row
        bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(t("contacts.search_ph"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh)

        self.add_btn = QPushButton(t("contacts.add"))
        self.add_btn.clicked.connect(self.add_contact)

        self.edit_btn = QPushButton(t("common.edit"))
        self.edit_btn.setEnabled(False)
        self.edit_btn.clicked.connect(self.edit_selected)

        self.delete_btn = QPushButton(t("common.delete"))
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self.delete_selected)

        self.count_label = QLabel(t("contacts.count_many", n=0))

        bar.addWidget(self.search_edit, 1)
        bar.addWidget(self.add_btn)
        bar.addWidget(self.edit_btn)
        bar.addWidget(self.delete_btn)
        bar.addWidget(self.count_label)
        layout.addLayout(bar)

        # Table
        headers = [
            t("contacts.col.last_name"),
            t("contacts.col.first_name"),
            t("contacts.col.street"),
            t("contacts.col.no"),
            t("contacts.col.postal"),
            t("contacts.col.city"),
            t("contacts.col.last_used"),
        ]
        self.table = QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(False)

        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)

        self.table.itemSelectionChanged.connect(self._update_button_state)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self.edit_selected())
        layout.addWidget(self.table, 1)

        delete_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.table)
        delete_shortcut.activated.connect(self.delete_selected)

        self.refresh()

    def refresh(self) -> None:
        selected_uuid = self._selected_uuid()
        query = self.search_edit.text().strip()
        self._items = self.db.list_addresses(include_deleted=False, search=query)

        self.table.setRowCount(len(self._items))
        reselect_row = -1
        for row, addr in enumerate(self._items):
            values = (
                addr.last_name,
                addr.first_name,
                addr.street,
                addr.house_number,
                addr.postal_code,
                addr.city,
                _format_epoch_ms(addr.last_selected_date),
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, addr.uuid)
                self.table.setItem(row, col, item)
            if addr.uuid == selected_uuid:
                reselect_row = row

        if reselect_row >= 0:
            self.table.selectRow(reselect_row)

        count_text = (
            t("contacts.count_one")
            if len(self._items) == 1
            else t("contacts.count_many", n=len(self._items))
        )
        self.count_label.setText(count_text)
        self._update_button_state()
        self._schedule_repaint()

    def _schedule_repaint(self) -> None:
        """Force a Wayland-safe viewport flush after modal dialogs close."""
        self.table.viewport().update()
        self.update()
        QTimer.singleShot(0, self.table.viewport().update)

    def _selected_uuid(self) -> str | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _update_button_state(self) -> None:
        has_sel = self._selected_uuid() is not None
        self.edit_btn.setEnabled(has_sel)
        self.delete_btn.setEnabled(has_sel)

    def add_contact(self) -> None:
        dlg = ContactDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_address(dlg.build_address(), touch_updated_at=True)
            self.refresh()
            self.data_changed.emit()

    def edit_selected(self) -> None:
        uid = self._selected_uuid()
        if not uid:
            return
        existing = self.db.get_address(uid)
        if not existing:
            return
        dlg = ContactDialog(address=existing, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_address(dlg.build_address(), touch_updated_at=True)
            self.refresh()
            self.data_changed.emit()

    def delete_selected(self) -> None:
        uid = self._selected_uuid()
        if not uid:
            return
        existing = self.db.get_address(uid)
        if not existing:
            return
        answer = QMessageBox.question(
            self,
            t("contacts.del.title"),
            t("contacts.del.msg", name=existing.display_name),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.db.soft_delete_address(uid)
            self.refresh()
            self.data_changed.emit()
