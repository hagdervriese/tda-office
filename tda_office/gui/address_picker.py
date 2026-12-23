"""Smart multi-word Address & Contact Picker (inline autocomplete + searchable dialog)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QSortFilterProxyModel,
    Qt,
    QTimer,
)
from PySide6.QtGui import QKeyEvent, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.i18n import t
from tda_office.core.models import Address

_FOLD_SIMPLE = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss"})
_FOLD_DIGRAPH = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _contact_haystacks(contact: Address) -> tuple[str, str, str]:
    """Return (raw_lower, simple_folded, digraph_folded) searchable strings for a Contact."""
    raw = " ".join(
        p
        for p in (
            contact.first_name,
            contact.last_name,
            contact.display_name,
            contact.street,
            contact.house_number,
            contact.postal_code,
            contact.city,
            contact.formatted_address,
        )
        if p
    ).lower()
    return raw, raw.translate(_FOLD_SIMPLE), raw.translate(_FOLD_DIGRAPH)


def match_contact(contact: Address, query: str) -> bool:
    """Multi-word, order-independent, German umlaut/ß-tolerant contact search."""
    tokens = [tok for tok in query.strip().lower().split() if tok]
    if not tokens:
        return True
    raw, simple, digraph = _contact_haystacks(contact)
    for tok in tokens:
        tok_simple = tok.translate(_FOLD_SIMPLE)
        tok_digraph = tok.translate(_FOLD_DIGRAPH)
        if not (
            tok in raw
            or tok_simple in simple
            or tok_digraph in digraph
            or tok in digraph
        ):
            return False
    return True


def filter_contacts(
    contacts: list[Address],
    query: str,
    require_address: bool = False,
) -> list[Address]:
    """Filter and sort contacts matching `query` (order-independent multi-word)."""
    pool = [c for c in contacts if (c.formatted_address.strip() if require_address else True)]
    matched = [c for c in pool if match_contact(c, query)]
    matched.sort(key=lambda c: (c.display_name.lower(), c.formatted_address.lower()))
    return matched


class _AddressFilterProxy(QSortFilterProxyModel):
    """Proxy model that filters contacts using `match_contact` across name + address."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._query = ""

    def set_query(self, query: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._query = query
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self._query = query
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:  # noqa: N802
        if not self._query.strip():
            return False
        src = self.sourceModel()
        if src is None:
            return False
        idx = src.index(source_row, 0, source_parent)
        contact = idx.data(Qt.ItemDataRole.UserRole)
        if not isinstance(contact, Address):
            return False
        return match_contact(contact, self._query)


class AddressAutocompleteController(QObject):
    """Attaches smart multi-word Contact+Address autocomplete to a QLineEdit."""

    def __init__(
        self,
        line_edit: QLineEdit,
        contacts: list[Address],
        *,
        insert_mode: str = "address",  # "address" or "name"
        on_contact_picked: Callable[[Address], None] | None = None,
    ) -> None:
        super().__init__(line_edit)
        self.line_edit = line_edit
        self.insert_mode = insert_mode
        self.on_contact_picked = on_contact_picked

        self.source_model = QStandardItemModel(self)
        sorted_contacts = sorted(
            [c for c in contacts if (c.formatted_address.strip() if insert_mode == "address" else c.display_name != "(Unnamed)")],
            key=lambda c: (c.display_name.lower(), c.formatted_address.lower()),
        )
        for c in sorted_contacts:
            if c.formatted_address:
                label = f"{c.display_name} — {c.formatted_address}"
            else:
                label = c.display_name
            item = QStandardItem(label)
            item.setData(c, Qt.ItemDataRole.UserRole)
            self.source_model.appendRow(item)

        self.proxy = _AddressFilterProxy(self)
        self.proxy.setSourceModel(self.source_model)

        self.completer = QCompleter(self.proxy, line_edit)
        self.completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setMaxVisibleItems(10)
        self.completer.popup().setMinimumWidth(420)
        self.completer.activated[QModelIndex].connect(self._on_activated)

        line_edit.setCompleter(self.completer)
        line_edit.textEdited.connect(self._on_text_edited)

    def _on_text_edited(self, text: str) -> None:
        self.proxy.set_query(text)
        if text.strip() and self.proxy.rowCount() > 0:
            self.completer.complete()
            self.completer.popup().viewport().update()
            QTimer.singleShot(0, self.completer.popup().viewport().update)
        else:
            self.completer.popup().hide()

    def _on_activated(self, index: QModelIndex) -> None:
        contact = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(contact, Address):
            return
        # Defer by one tick so our clean value overrides QCompleter's default DisplayRole insertion.
        QTimer.singleShot(0, lambda c=contact: self._apply_contact(c))

    def _apply_contact(self, contact: Address) -> None:
        if self.insert_mode == "name":
            val = contact.display_name if contact.display_name != "(Unnamed)" else ""
        else:
            val = contact.formatted_address or contact.display_name
        if val:
            self.line_edit.setText(val)
            self.line_edit.setCursorPosition(len(val))
        if self.on_contact_picked is not None:
            self.on_contact_picked(contact)


def attach_address_completer(
    line_edit: QLineEdit,
    contacts: list[Address],
    on_contact_picked: Callable[[Address], None] | None = None,
) -> AddressAutocompleteController | None:
    """Attach multi-word name+address inline autocomplete that inserts the clean address."""
    if not contacts:
        return None
    ctrl = AddressAutocompleteController(
        line_edit,
        contacts,
        insert_mode="address",
        on_contact_picked=on_contact_picked,
    )
    line_edit._addr_completer_ctrl = ctrl  # type: ignore[attr-defined]
    return ctrl


def attach_passenger_completer(
    line_edit: QLineEdit,
    contacts: list[Address],
    on_contact_picked: Callable[[Address], None] | None = None,
) -> AddressAutocompleteController | None:
    """Attach multi-word contact autocomplete that inserts the contact's display name."""
    if not contacts:
        return None
    ctrl = AddressAutocompleteController(
        line_edit,
        contacts,
        insert_mode="name",
        on_contact_picked=on_contact_picked,
    )
    line_edit._pax_completer_ctrl = ctrl  # type: ignore[attr-defined]
    return ctrl


class ContactPickerDialog(QDialog):
    """Searchable Contact & Address picker dialog (replaces plain QInputDialog dropdown)."""

    def __init__(
        self,
        contacts: list[Address],
        *,
        initial_query: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._all_contacts = sorted(
            contacts,
            key=lambda c: (c.display_name.lower(), c.formatted_address.lower()),
        )
        self._filtered: list[Address] = []
        self.selected_contact: Address | None = None

        self.setWindowTitle(t("templates.pick_contact_title"))
        self.resize(620, 440)

        layout = QVBoxLayout(self)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText(t("addrpicker.search_ph"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        self.search_edit.installEventFilter(self)
        self.count_label = QLabel("", self)
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.count_label)
        layout.addLayout(search_row)

        self.table = QTableWidget(0, 2, self)
        self.table.setHorizontalHeaderLabels(
            [t("addrpicker.col_name"), t("addrpicker.col_address")]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 220)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._accept_selected())
        self.table.itemSelectionChanged.connect(self._update_ok_button)
        layout.addWidget(self.table, 1)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t("addrpicker.select_btn"))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        self.buttons.accepted.connect(self._accept_selected)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        if initial_query.strip():
            self.search_edit.setText(initial_query.strip())
        self._apply_filter()
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.search_edit and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            key = event.key()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self.table.rowCount() > 0:
                cur = self.table.currentRow()
                if cur < 0:
                    nxt = 0
                elif key == Qt.Key.Key_Down:
                    nxt = min(self.table.rowCount() - 1, cur + 1)
                else:
                    nxt = max(0, cur - 1)
                self.table.selectRow(nxt)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self.table.rowCount() > 0:
                    self._accept_selected()
                return True
        return super().eventFilter(obj, event)

    def _apply_filter(self) -> None:
        query = self.search_edit.text()
        self._filtered = filter_contacts(self._all_contacts, query, require_address=False)
        self.table.setRowCount(len(self._filtered))
        for r, c in enumerate(self._filtered):
            self.table.setItem(r, 0, QTableWidgetItem(c.display_name))
            self.table.setItem(r, 1, QTableWidgetItem(c.formatted_address or "—"))

        self.count_label.setText(
            t("addrpicker.count", shown=len(self._filtered), total=len(self._all_contacts))
        )
        if self._filtered:
            self.table.selectRow(0)
        else:
            self.table.clearSelection()
        self._update_ok_button()
        self.table.viewport().update()
        QTimer.singleShot(0, self.table.viewport().update)

    def _update_ok_button(self) -> None:
        ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setEnabled(0 <= self.table.currentRow() < len(self._filtered))

    def _accept_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._filtered):
            self.selected_contact = self._filtered[row]
            self.accept()


def pick_contact_dialog(
    contacts: list[Address],
    *,
    parent: QWidget | None = None,
    initial_query: str = "",
) -> Address | None:
    """Open searchable ContactPickerDialog (or show info if no contacts exist yet)."""
    if not contacts:
        QMessageBox.information(
            parent,
            t("templates.no_contacts_title"),
            t("templates.no_contacts_msg"),
        )
        return None
    # If initial_query already matches an exact contact formatted_address, start with empty search
    # so the user immediately sees the full list to pick a different address.
    q = initial_query.strip()
    if q and any(c.formatted_address.strip().lower() == q.lower() for c in contacts):
        q = ""
    dlg = ContactPickerDialog(contacts, initial_query=q, parent=parent)
    if dlg.exec() == QDialog.DialogCode.Accepted:
        return dlg.selected_contact
    return None
