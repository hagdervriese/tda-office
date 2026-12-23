"""Pixel/Material-style 24-hour analog ClockTimePickerDialog + inline HH:MM TimePickerWidget."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTime, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.i18n import t


class _ZeroPaddedSpinBox(QSpinBox):
    """QSpinBox that formats 0..59 as two zero-padded digits and <0 as '--'."""

    def textFromValue(self, val: int) -> str:  # noqa: N802
        if val < 0:
            return "--"
        return f"{val:02d}"


class ClockFaceWidget(QWidget):
    """Antialiased 24-hour analog clock face (dual-ring hours 00-11/12-23, 5-min minutes)."""

    hour_changed = Signal(int)
    hour_committed = Signal(int)
    minute_changed = Signal(int)

    _SIZE = 276
    _DIAL_R = 128.0
    _OUTER_R = 102.0
    _INNER_R = 64.0
    _SPLIT_R = 83.0
    _OUTER_BUBBLE_R = 19.0
    _INNER_BUBBLE_R = 16.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(self._SIZE, self._SIZE)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._mode: str = "hour"  # "hour" or "minute"
        self._hour: int = 8
        self._minute: int = 0
        self._dragging: bool = False
        self._hover_value: int | None = None

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in ("hour", "minute"):
            return
        self._mode = mode
        self._hover_value = None
        self.update()

    def set_time(self, hour: int, minute: int) -> None:
        self._hour = max(0, min(23, int(hour)))
        self._minute = max(0, min(59, int(minute)))
        self.update()

    def _center(self) -> tuple[float, float]:
        return self.width() / 2.0, self.height() / 2.0

    @staticmethod
    def _angle_rad_for_sector(sector_12: float) -> float:
        """Convert 12-hour sector (0 = 12 o'clock, 3 = 3 o'clock) to radians."""
        return math.radians(sector_12 * 30.0 - 90.0)

    def _point_for_value(self, value: int, mode: str) -> tuple[QPointF, float]:
        cx, cy = self._center()
        if mode == "hour":
            is_inner = value >= 12
            radius = self._INNER_R if is_inner else self._OUTER_R
            bubble_r = self._INNER_BUBBLE_R if is_inner else self._OUTER_BUBBLE_R
            angle = self._angle_rad_for_sector(value % 12)
        else:
            radius = self._OUTER_R
            bubble_r = self._OUTER_BUBBLE_R
            angle = self._angle_rad_for_sector(value / 5.0)
        return QPointF(cx + radius * math.cos(angle), cy + radius * math.sin(angle)), bubble_r

    def value_at_pos(self, pos: QPointF) -> int | None:
        """Map a widget coordinate to an hour (0-23) or 5-minute step (0..55)."""
        cx, cy = self._center()
        dx = pos.x() - cx
        dy = pos.y() - cy
        dist = math.hypot(dx, dy)
        if dist < 10.0 or dist > self._DIAL_R + 10.0:
            return None

        deg = (math.degrees(math.atan2(dy, dx)) + 90.0) % 360.0
        sector = int((deg + 15.0) // 30.0) % 12

        if self._mode == "hour":
            return (12 + sector) if dist < self._SPLIT_R else sector
        return sector * 5

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._apply_pointer(event.position())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            self._apply_pointer(event.position())
            event.accept()
            return
        val = self.value_at_pos(event.position())
        if val != self._hover_value:
            self._hover_value = val
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            val = self._apply_pointer(event.position())
            if self._mode == "hour" and val is not None:
                self.hour_committed.emit(val)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_value is not None:
            self._hover_value = None
            self.update()
        super().leaveEvent(event)

    def _apply_pointer(self, pos: QPointF) -> int | None:
        val = self.value_at_pos(pos)
        if val is None:
            return None
        if self._mode == "hour":
            if val != self._hour:
                self._hour = val
                self.update()
                self.hour_changed.emit(self._hour)
            return self._hour
        if val != self._minute:
            self._minute = val
            self.update()
            self.minute_changed.emit(self._minute)
        return self._minute

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        pal = self.palette()
        dial_bg = pal.color(QPalette.ColorRole.Base)
        dial_border = pal.color(QPalette.ColorRole.Mid)
        text_col = pal.color(QPalette.ColorRole.WindowText)
        inner_text_col = QColor(text_col)
        inner_text_col.setAlpha(195)
        accent = pal.color(QPalette.ColorRole.Highlight)
        on_accent = pal.color(QPalette.ColorRole.HighlightedText)
        hover_col = QColor(accent)
        hover_col.setAlpha(45)

        cx, cy = self._center()
        center = QPointF(cx, cy)

        # 1. Dial background circle
        painter.setPen(QPen(dial_border, 1.4))
        painter.setBrush(dial_bg)
        painter.drawEllipse(center, self._DIAL_R, self._DIAL_R)

        # Subtle inner ring guide in Hour mode
        if self._mode == "hour":
            guide_col = QColor(dial_border)
            guide_col.setAlpha(85)
            painter.setPen(QPen(guide_col, 1.0, Qt.PenStyle.DotLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(center, self._SPLIT_R, self._SPLIT_R)

        # 2. Hover halo (when not on the already-selected slot)
        active_val = self._hour if self._mode == "hour" else self._minute
        if self._hover_value is not None and self._hover_value != active_val:
            h_pt, h_r = self._point_for_value(self._hover_value, self._mode)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover_col)
            painter.drawEllipse(h_pt, h_r, h_r)

        # 3. Clock hand + selection bubble + center pivot
        sel_pt, sel_r = self._point_for_value(active_val, self._mode)
        painter.setPen(QPen(accent, 2.4))
        painter.drawLine(center, sel_pt)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(sel_pt, sel_r, sel_r)
        painter.drawEllipse(center, 4.5, 4.5)

        # If minute is not a 5-min multiple, draw a crisp center dot inside the bubble
        if self._mode == "minute" and (self._minute % 5) != 0:
            painter.setBrush(on_accent)
            painter.drawEllipse(sel_pt, 3.0, 3.0)

        # 4. Dial labels
        outer_font = QFont(self.font())
        outer_font.setPointSizeF(11.0)
        outer_font.setWeight(QFont.Weight.DemiBold)

        inner_font = QFont(self.font())
        inner_font.setPointSizeF(9.5)
        inner_font.setWeight(QFont.Weight.Normal)

        if self._mode == "hour":
            # Outer ring: first 12 hours of the day (00..11)
            painter.setFont(outer_font)
            for h in range(12):
                pt, br = self._point_for_value(h, "hour")
                painter.setPen(on_accent if h == self._hour else text_col)
                rect = QRectF(pt.x() - br, pt.y() - br, br * 2.0, br * 2.0)
                painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), f"{h:02d}")

            # Inner ring: second 12 hours of the day (12..23)
            painter.setFont(inner_font)
            for h in range(12, 24):
                pt, br = self._point_for_value(h, "hour")
                painter.setPen(on_accent if h == self._hour else inner_text_col)
                rect = QRectF(pt.x() - br, pt.y() - br, br * 2.0, br * 2.0)
                painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), f"{h:02d}")
        else:
            # Single outer ring: 5-minute steps (00..55)
            painter.setFont(outer_font)
            for m in range(0, 60, 5):
                pt, br = self._point_for_value(m, "minute")
                is_sel = m == self._minute
                painter.setPen(on_accent if is_sel else text_col)
                rect = QRectF(pt.x() - br, pt.y() - br, br * 2.0, br * 2.0)
                painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), f"{m:02d}")


class ClockTimePickerDialog(QDialog):
    """Android Pixel-style 24-hour clock dialog with clickable HH:MM header and OK button."""

    def __init__(self, initial: QTime, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("time.dlg_title"))
        self.setModal(True)

        self._hour = initial.hour() if initial.isValid() else 8
        self._minute = initial.minute() if initial.isValid() else 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        # --- Top clickable HH : MM digital readout ---
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        hdr_row.addStretch(1)

        self.hour_btn = QPushButton(self)
        self.hour_btn.setFixedSize(82, 58)
        self.hour_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hour_btn.setToolTip(t("time.hour"))
        self.hour_btn.clicked.connect(lambda: self.set_mode("hour"))

        colon_lbl = QLabel(":", self)
        colon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        colon_font = QFont(self.font())
        colon_font.setPointSizeF(24.0)
        colon_font.setBold(True)
        colon_lbl.setFont(colon_font)

        self.minute_btn = QPushButton(self)
        self.minute_btn.setFixedSize(82, 58)
        self.minute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.minute_btn.setToolTip(t("time.minute"))
        self.minute_btn.clicked.connect(lambda: self.set_mode("minute"))

        hdr_row.addWidget(self.hour_btn)
        hdr_row.addWidget(colon_lbl)
        hdr_row.addWidget(self.minute_btn)
        hdr_row.addStretch(1)
        layout.addLayout(hdr_row)

        # Mode hint label
        self.hint_label = QLabel(self)
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setStyleSheet("color: palette(placeholderText); font-size: 11px;")
        layout.addWidget(self.hint_label)

        # --- Radial 24h Clock Face ---
        dial_row = QHBoxLayout()
        dial_row.addStretch(1)
        self.clock_face = ClockFaceWidget(self)
        self.clock_face.set_time(self._hour, self._minute)
        self.clock_face.hour_changed.connect(self._on_hour_changed)
        self.clock_face.hour_committed.connect(self._on_hour_committed)
        self.clock_face.minute_changed.connect(self._on_minute_changed)
        dial_row.addWidget(self.clock_face)
        dial_row.addStretch(1)
        layout.addLayout(dial_row)

        # --- Final Set Time / Cancel buttons ---
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_btn.setText(t("time.ok_btn"))
        ok_btn.setDefault(True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.set_mode("hour")
        self._refresh_header()
        self.adjustSize()
        self.setFixedSize(self.sizeHint())

    def selected_time(self) -> QTime:
        return QTime(self._hour, self._minute)

    def set_mode(self, mode: str) -> None:
        self.clock_face.set_mode(mode)
        self._refresh_header()

    def _on_hour_changed(self, hour: int) -> None:
        self._hour = hour
        self._refresh_header()

    def _on_hour_committed(self, hour: int) -> None:
        self._hour = hour
        self.set_mode("minute")

    def _on_minute_changed(self, minute: int) -> None:
        self._minute = minute
        self._refresh_header()

    def _refresh_header(self) -> None:
        self.hour_btn.setText(f"{self._hour:02d}")
        self.minute_btn.setText(f"{self._minute:02d}")

        active_style = (
            "QPushButton {"
            "  font-size: 26px; font-weight: bold; border-radius: 10px;"
            "  background-color: palette(highlight);"
            "  color: palette(highlighted-text);"
            "  border: 2px solid palette(highlight);"
            "}"
        )
        inactive_style = (
            "QPushButton {"
            "  font-size: 26px; font-weight: bold; border-radius: 10px;"
            "  background-color: palette(base);"
            "  color: palette(window-text);"
            "  border: 1px solid palette(mid);"
            "}"
            "QPushButton:hover { border: 1px solid palette(highlight); }"
        )

        is_hour = self.clock_face.mode == "hour"
        self.hour_btn.setStyleSheet(active_style if is_hour else inactive_style)
        self.minute_btn.setStyleSheet(inactive_style if is_hour else active_style)
        self.hint_label.setText(t("time.hint_hour") if is_hour else t("time.hint_minute"))


class TimePickerWidget(QWidget):
    """24-hour time picker combining HH:MM spinboxes with an Android Pixel-style clock dialog."""

    timeChanged = Signal(QTime)  # noqa: N815

    def __init__(
        self,
        initial: QTime | None = None,
        parent: QWidget | None = None,
        *,
        allow_empty: bool = False,
    ) -> None:
        super().__init__(parent)
        self._allow_empty = allow_empty

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.hour_spin = _ZeroPaddedSpinBox(self)
        self.hour_spin.setRange(-1 if allow_empty else 0, 23)
        if allow_empty:
            self.hour_spin.setSpecialValueText("--")
        self.hour_spin.setWrapping(not allow_empty)
        self.hour_spin.setMinimumWidth(58)
        self.hour_spin.setToolTip(t("time.hour_tip"))

        colon = QLabel("<b>:</b>", self)

        self.minute_spin = _ZeroPaddedSpinBox(self)
        self.minute_spin.setRange(-1 if allow_empty else 0, 59)
        if allow_empty:
            self.minute_spin.setSpecialValueText("--")
        self.minute_spin.setWrapping(not allow_empty)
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

        if initial is not None and initial.isValid():
            self.setTime(initial)
        elif allow_empty:
            self.clear_time()
        else:
            self.setTime(QTime(8, 0))

        self.hour_spin.valueChanged.connect(self._on_hour_spin_changed)
        self.minute_spin.valueChanged.connect(self._on_minute_spin_changed)

    def has_time(self) -> bool:
        return self.hour_spin.value() >= 0 and self.minute_spin.value() >= 0

    def time(self) -> QTime:
        if not self.has_time():
            return QTime()
        return QTime(self.hour_spin.value(), self.minute_spin.value())

    def clear_time(self) -> None:
        if not self._allow_empty:
            return
        self.hour_spin.blockSignals(True)
        self.minute_spin.blockSignals(True)
        self.hour_spin.setValue(-1)
        self.minute_spin.setValue(-1)
        self.hour_spin.blockSignals(False)
        self.minute_spin.blockSignals(False)
        self._emit_changed()

    def setTime(self, qtime: QTime) -> None:  # noqa: N802
        if not qtime.isValid():
            if self._allow_empty:
                self.clear_time()
            return
        self.hour_spin.blockSignals(True)
        self.minute_spin.blockSignals(True)
        self.hour_spin.setValue(qtime.hour())
        self.minute_spin.setValue(qtime.minute())
        self.hour_spin.blockSignals(False)
        self.minute_spin.blockSignals(False)
        self._emit_changed()

    def _on_hour_spin_changed(self, val: int) -> None:
        if val >= 0 and self.minute_spin.value() < 0:
            self.minute_spin.blockSignals(True)
            self.minute_spin.setValue(0)
            self.minute_spin.blockSignals(False)
        self._emit_changed()

    def _on_minute_spin_changed(self, val: int) -> None:
        if val >= 0 and self.hour_spin.value() < 0:
            self.hour_spin.blockSignals(True)
            self.hour_spin.setValue(0)
            self.hour_spin.blockSignals(False)
        self._emit_changed()

    def _emit_changed(self) -> None:
        self.timeChanged.emit(self.time())

    def open_popup(self) -> None:
        seed = self.time() if self.has_time() else QTime(8, 0)
        dlg = ClockTimePickerDialog(seed, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.setTime(dlg.selected_time())
