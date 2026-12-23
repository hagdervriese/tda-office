"""Ride Templates management view and edit dialog with Contacts picker."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
from tda_office.core.i18n import label_payment, t
from tda_office.core.models import VALID_PAYMENT_TYPES, Address, RideTemplate
from tda_office.gui.address_picker import (
    attach_address_completer,
    attach_passenger_completer,
    pick_contact_dialog,
)


class TemplateDialog(QDialog):
    """Add or edit a Ride Template, with quick Contact address completion/picking."""

    def __init__(
        self,
        contacts: list[Address],
        template: RideTemplate | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._contacts = contacts
        self._template = template or RideTemplate()
        self.setWindowTitle(t("templates.dlg.edit") if template else t("templates.dlg.new"))
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit(self._template.template_name)
        self.name_edit.setPlaceholderText(t("templates.dlg.name_ph"))

        self.passenger_edit = QLineEdit(self._template.passenger)
        attach_passenger_completer(self.passenger_edit, contacts)

        self.payer_edit = QLineEdit(self._template.payer)
        self.payer_edit.setPlaceholderText(t("templates.dlg.payer_ph"))

        start_row = QHBoxLayout()
        self.start_edit = QLineEdit(self._template.start_address)
        attach_address_completer(
            self.start_edit,
            contacts,
            on_contact_picked=self._maybe_fill_passenger,
        )
        pick_start_btn = QPushButton(t("common.pick"))
        pick_start_btn.setToolTip(t("templates.dlg.pick_start_tip"))
        pick_start_btn.clicked.connect(
            lambda: self._pick_contact_into(self.start_edit, fill_passenger=True)
        )
        start_row.addWidget(self.start_edit, 1)
        start_row.addWidget(pick_start_btn)

        dest_row = QHBoxLayout()
        self.dest_edit = QLineEdit(self._template.destination_address)
        attach_address_completer(self.dest_edit, contacts)
        pick_dest_btn = QPushButton(t("common.pick"))
        pick_dest_btn.setToolTip(t("templates.dlg.pick_dest_tip"))
        pick_dest_btn.clicked.connect(
            lambda: self._pick_contact_into(self.dest_edit, fill_passenger=False)
        )
        dest_row.addWidget(self.dest_edit, 1)
        dest_row.addWidget(pick_dest_btn)

        self.payment_combo = QComboBox()
        for code in VALID_PAYMENT_TYPES:
            self.payment_combo.addItem(label_payment(code), code)
        idx = self.payment_combo.findData(self._template.type_payment)
        if idx >= 0:
            self.payment_combo.setCurrentIndex(idx)

        form.addRow(f"{t('templates.col.name')}:", self.name_edit)
        form.addRow(f"{t('templates.col.passenger')}:", self.passenger_edit)
        form.addRow(f"{t('templates.col.payer')}:", self.payer_edit)
        form.addRow(f"{t('templates.col.start')}:", start_row)
        form.addRow(f"{t('templates.col.dest')}:", dest_row)
        form.addRow(f"{t('templates.col.payment')}:", self.payment_combo)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(t("common.save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.name_edit.setFocus()

    def _maybe_fill_passenger(self, contact: Address) -> None:
        if not self.passenger_edit.text().strip() and contact.display_name != "(Unnamed)":
            self.passenger_edit.setText(contact.display_name)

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

    def _on_accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(
                self,
                t("templates.dlg.missing_title"),
                t("templates.dlg.missing_msg"),
            )
            return
        self.accept()

    def build_template(self) -> RideTemplate:
        return RideTemplate(
            uuid=self._template.uuid,
            template_name=self.name_edit.text().strip(),
            payer=self.payer_edit.text().strip(),
            passenger=self.passenger_edit.text().strip(),
            start_address=self.start_edit.text().strip(),
            destination_address=self.dest_edit.text().strip(),
            type_payment=str(self.payment_combo.currentData() or "Cash"),
            updated_at=self._template.updated_at,
            deleted_at=None,
        )


class TemplatesView(QWidget):
    """Searchable table for viewing, adding, editing, and deleting Ride Templates."""

    data_changed = Signal()

    _HEADERS = (
        "Template Name",
        "Passenger",
        "Payer",
        "Start Address",
        "Destination",
        "Payment",
    )

    def __init__(self, db: TdaDatabase, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._items: list[RideTemplate] = []

        layout = QVBoxLayout(self)

        bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(t("templates.search_ph"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh)

        self.add_btn = QPushButton(t("templates.add"))
        self.add_btn.clicked.connect(self.add_template)

        self.edit_btn = QPushButton(t("common.edit"))
        self.edit_btn.setEnabled(False)
        self.edit_btn.clicked.connect(self.edit_selected)

        self.delete_btn = QPushButton(t("common.delete"))
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self.delete_selected)

        self.count_label = QLabel(t("templates.count_many", n=0))

        bar.addWidget(self.search_edit, 1)
        bar.addWidget(self.add_btn)
        bar.addWidget(self.edit_btn)
        bar.addWidget(self.delete_btn)
        bar.addWidget(self.count_label)
        layout.addLayout(bar)

        headers = [
            t("templates.col.name"),
            t("templates.col.passenger"),
            t("templates.col.payer"),
            t("templates.col.start"),
            t("templates.col.dest"),
            t("templates.col.payment"),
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
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)

        self.table.itemSelectionChanged.connect(self._update_button_state)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self.edit_selected())
        layout.addWidget(self.table, 1)

        delete_shortcut = QShortcut(QKeySequence.StandardKey.Delete, self.table)
        delete_shortcut.activated.connect(self.delete_selected)

        self.refresh()

    def refresh(self) -> None:
        selected_uuid = self._selected_uuid()
        query = self.search_edit.text().strip()
        self._items = self.db.list_ride_templates(include_deleted=False, search=query)

        self.table.setRowCount(len(self._items))
        reselect_row = -1
        for row, tpl in enumerate(self._items):
            values = (
                tpl.template_name,
                tpl.passenger,
                tpl.payer,
                tpl.start_address,
                tpl.destination_address,
                label_payment(tpl.type_payment),
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, tpl.uuid)
                self.table.setItem(row, col, item)
            if tpl.uuid == selected_uuid:
                reselect_row = row

        if reselect_row >= 0:
            self.table.selectRow(reselect_row)

        count_text = (
            t("templates.count_one")
            if len(self._items) == 1
            else t("templates.count_many", n=len(self._items))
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

    def add_template(self) -> None:
        contacts = self.db.list_addresses(include_deleted=False)
        dlg = TemplateDialog(contacts=contacts, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_ride_template(dlg.build_template(), touch_updated_at=True)
            self.refresh()
            self.data_changed.emit()

    def edit_selected(self) -> None:
        uid = self._selected_uuid()
        if not uid:
            return
        existing = self.db.get_ride_template(uid)
        if not existing:
            return
        contacts = self.db.list_addresses(include_deleted=False)
        dlg = TemplateDialog(contacts=contacts, template=existing, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.db.save_ride_template(dlg.build_template(), touch_updated_at=True)
            self.refresh()
            self.data_changed.emit()

    def delete_selected(self) -> None:
        uid = self._selected_uuid()
        if not uid:
            return
        existing = self.db.get_ride_template(uid)
        if not existing:
            return
        answer = QMessageBox.question(
            self,
            t("templates.del.title"),
            t("templates.del.msg", name=existing.template_name),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.db.soft_delete_ride_template(uid)
            self.refresh()
            self.data_changed.emit()
