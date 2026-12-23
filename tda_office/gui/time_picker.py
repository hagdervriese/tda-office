"""Intuitive Qt 6 TimePickerWidget (zero-padded HH:MM + 2-click grid popup)."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTime, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


from tda_office.core.i18n import t


class _ZeroPaddedSpinBox(QSpinBox):
    """QSpinBox that always formats values as two zero-padded digits (00..59)."""

    def textFromValue(self, val: int) -> str:  # noqa: N802
        return f"{val:02d}"


class _TimeGridPopup(QFrame):
    """Popup grid with 00-23 hour buttons and :00-:55 (5-min) minute buttons."""

    hour_selected = Signal(int)
    minute_selected = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Raised)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        layout.addWidget(QLabel(f"<b>{t('time.hour')}</b>"))
        hour_grid = QGridLayout()
        hour_grid.setSpacing(4)
        self._hour_btns: dict[int, QToolButton] = {}
        for h in range(24):
            btn = QToolButton(self)
            btn.setText(f"{h:02d}")
            btn.setCheckable(True)
            btn.setAutoRaise(False)
            btn.setMinimumSize(36, 28)
            btn.clicked.connect(lambda _checked, hr=h: self._on_hour_clicked(hr))
            hour_grid.addWidget(btn, h // 6, h % 6)
            self._hour_btns[h] = btn
        layout.addLayout(hour_grid)

        layout.addWidget(QLabel(f"<b>{t('time.minute')}</b>"))
        min_grid = QGridLayout()
        min_grid.setSpacing(4)
        self._min_btns: dict[int, QToolButton] = {}
        for idx, m in enumerate(range(0, 60, 5)):
            btn = QToolButton(self)
            btn.setText(f":{m:02d}")
            btn.setCheckable(True)
            btn.setAutoRaise(False)
            btn.setMinimumSize(36, 28)
            btn.clicked.connect(lambda _checked, mn=m: self._on_minute_clicked(mn))
            min_grid.addWidget(btn, idx // 6, idx % 6)
            self._min_btns[m] = btn
        layout.addLayout(min_grid)

    def set_current(self, hour: int, minute: int) -> None:
        for h, btn in self._hour_btns.items():
            btn.setChecked(h == hour)
        for m, btn in self._min_btns.items():
            btn.setChecked(m == minute)

    def _on_hour_clicked(self, hour: int) -> None:
        for h, btn in self._hour_btns.items():
            btn.setChecked(h == hour)
        self.hour_selected.emit(hour)

    def _on_minute_clicked(self, minute: int) -> None:
        for m, btn in self._min_btns.items():
            btn.setChecked(m == minute)
        self.minute_selected.emit(minute)
        self.close()


class TimePickerWidget(QWidget):
    """Clean 24-hour time picker combining HH:MM spinboxes with a 2-click grid popup."""

    timeChanged = Signal(QTime)  # noqa: N815

    def __init__(self, initial: QTime | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._popup: _TimeGridPopup | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.hour_spin = _ZeroPaddedSpinBox(self)
        self.hour_spin.setRange(0, 23)
        self.hour_spin.setWrapping(True)
        self.hour_spin.setMinimumWidth(58)
        self.hour_spin.setToolTip(t("time.hour_tip"))

        colon = QLabel("<b>:</b>", self)

        self.minute_spin = _ZeroPaddedSpinBox(self)
        self.minute_spin.setRange(0, 59)
        self.minute_spin.setWrapping(True)
        self.minute_spin.setMinimumWidth(58)
        self.minute_spin.setToolTip(t("time.minute_tip"))

        self.pick_btn = QPushButton(t("time.pick_btn"), self)
        self.pick_btn.setToolTip(t("time.pick_tip"))
        self.pick_btn.clicked.connect(self.open_popup)

        layout.addWidget(self.hour_spin)
        layout.addWidget(colon)
        layout.addWidget(self.minute_spin)
        layout.addWidget(self.pick_btn)
        layout.addStretch(1)

        init_time = initial if initial is not None and initial.isValid() else QTime(8, 0)
        self.setTime(init_time)

        self.hour_spin.valueChanged.connect(self._emit_changed)
        self.minute_spin.valueChanged.connect(self._emit_changed)

    def time(self) -> QTime:
        return QTime(self.hour_spin.value(), self.minute_spin.value())

    def setTime(self, qtime: QTime) -> None:  # noqa: N802
        if not qtime.isValid():
            return
        self.hour_spin.blockSignals(True)
        self.minute_spin.blockSignals(True)
        self.hour_spin.setValue(qtime.hour())
        self.minute_spin.setValue(qtime.minute())
        self.hour_spin.blockSignals(False)
        self.minute_spin.blockSignals(False)
        self._emit_changed()

    def _emit_changed(self) -> None:
        self.timeChanged.emit(self.time())

    def open_popup(self) -> None:
        if self._popup is None:
            self._popup = _TimeGridPopup(self)
            self._popup.hour_selected.connect(self.hour_spin.setValue)
            self._popup.minute_selected.connect(self.minute_spin.setValue)
        self._popup.set_current(self.hour_spin.value(), self.minute_spin.value())
        pos = self.pick_btn.mapToGlobal(QPoint(0, self.pick_btn.height() + 2))
        self._popup.move(pos)
        self._popup.show()
