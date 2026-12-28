"""Driver Efficiency Dashboard (native Qt 6 QPainter charts across up to last 20 shifts)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPalette, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from tda_office.core.database import TdaDatabase
from tda_office.core.efficiency_calc import (
    EfficiencyOverview,
    ShiftEfficiencyPoint,
    compute_efficiency_overview,
)
from tda_office.core.i18n import format_duration, get_language, t
from tda_office.core.models import UserAccount

_COL_BLUE = QColor("#2563eb")
_COL_GREEN = QColor("#16a34a")
_COL_AMBER = QColor("#d97706")
_COL_TEAL = QColor("#0d9488")


def _fmt_num(val: float, decimals: int = 2) -> str:
    txt = f"{val:,.{decimals}f}"
    if get_language() == "de":
        return txt.replace(",", "_").replace(".", ",").replace("_", ".")
    return txt


def _fmt_eur(val: float) -> str:
    return f"{_fmt_num(val, 2)} €"


def _fmt_km(val: float) -> str:
    if abs(val - round(val)) < 0.05:
        return f"{_fmt_num(round(val), 0)} km"
    return f"{_fmt_num(val, 1)} km"


def _nice_upper_bound(max_val: float, default_max: float = 10.0) -> float:
    """Compute a clean rounded Y-axis ceiling for crisp horizontal gridlines."""
    if max_val <= 0:
        return default_max
    raw = max_val * 1.15
    exp = math.floor(math.log10(raw))
    base = 10.0**exp
    frac = raw / base
    for step in (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
        if frac <= step:
            return step * base
    return 10.0 * base


class _KpiCard(QFrame):
    """Compact theme-aware KPI summary card with colored accent strip."""

    def __init__(self, title: str, accent_hex: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "QFrame {"
            "  background-color: palette(base);"
            "  border: 1px solid palette(mid);"
            f"  border-left: 4px solid {accent_hex};"
            "  border-radius: 6px;"
            "}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(3)

        self.title_lbl = QLabel(title, self)
        self.title_lbl.setStyleSheet(
            "border: none; background: transparent; color: palette(placeholderText); font-size: 11px; font-weight: bold;"
        )
        self.value_lbl = QLabel("—", self)
        self.value_lbl.setStyleSheet(
            "border: none; background: transparent; font-size: 20px; font-weight: bold;"
        )
        self.sub_lbl = QLabel("", self)
        self.sub_lbl.setWordWrap(True)
        self.sub_lbl.setStyleSheet(
            "border: none; background: transparent; color: palette(placeholderText); font-size: 11px;"
        )
        layout.addWidget(self.title_lbl)
        layout.addWidget(self.value_lbl)
        layout.addWidget(self.sub_lbl)

    def set_data(self, value: str, subtext: str) -> None:
        self.value_lbl.setText(value)
        self.sub_lbl.setText(subtext)


class _BaseChartCard(QWidget):
    """Base interactive QPainter chart card with hover crosshair & tooltip support."""

    def __init__(
        self,
        title: str,
        min_height: int = 230,
        right_margin: float = 18.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._right_margin = right_margin
        self._overview = EfficiencyOverview()
        self._hover_idx: int = -1
        self.setMinimumHeight(min_height)
        self.setMouseTracking(True)

    def set_overview(self, overview: EfficiencyOverview) -> None:
        self._overview = overview
        self._hover_idx = -1
        self.update()

    def _plot_rect(self) -> QRectF:
        left_m = 56.0
        return QRectF(
            left_m,
            42.0,
            max(60.0, self.width() - left_m - self._right_margin),
            max(60.0, self.height() - 78.0),
        )

    def _slot_center_x(self, idx: int, count: int, plot: QRectF) -> float:
        if count <= 1:
            return plot.center().x()
        step = plot.width() / count
        return plot.left() + step * (idx + 0.5)

    def _index_at_x(self, x: float) -> int:
        n = len(self._overview.points)
        if n == 0:
            return -1
        plot = self._plot_rect()
        if x < plot.left() - 10 or x > plot.right() + 10:
            return -1
        if n == 1:
            return 0
        step = plot.width() / n
        idx = int((x - plot.left()) / step)
        return max(0, min(n - 1, idx))

    def _tooltip_for_point(self, pt: ShiftEfficiencyPoint) -> str:
        return pt.full_date

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        idx = self._index_at_x(event.position().x())
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.update()
        if 0 <= idx < len(self._overview.points):
            tip = self._tooltip_for_point(self._overview.points[idx])
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)

    def _draw_card_frame(
        self,
        painter: QPainter,
        legend_items: list[tuple[str, QColor, bool]],
    ) -> tuple[QRectF, QColor, QColor, QColor]:
        pal = self.palette()
        bg = pal.color(QPalette.ColorRole.Base)
        border = pal.color(QPalette.ColorRole.Mid)
        text_col = pal.color(QPalette.ColorRole.WindowText)
        muted = QColor(text_col)
        muted.setAlpha(150)

        # Card container
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 6.0, 6.0)

        # Legend first (top right) so title gets all remaining width cleanly
        leg_font = QFont(self.font())
        leg_font.setPointSizeF(8.5)
        painter.setFont(leg_font)
        fm = painter.fontMetrics()
        rx = self.width() - 14.0
        for label, color, is_line in reversed(legend_items):
            tw = fm.horizontalAdvance(label)
            rx -= tw
            painter.setPen(muted)
            painter.drawText(QRectF(rx, 8, tw + 2, 24), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), label)
            rx -= 18.0
            if is_line:
                painter.setPen(QPen(color, 2.4))
                painter.drawLine(QPointF(rx, 20.0), QPointF(rx + 12.0, 20.0))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(QRectF(rx + 1.0, 15.0, 10.0, 10.0), 2.0, 2.0)
            rx -= 10.0

        # Title (elided only if truly narrow)
        title_font = QFont(self.font())
        title_font.setPointSizeF(10.0)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(text_col)
        avail_w = max(80.0, rx - 14.0)
        elided_title = painter.fontMetrics().elidedText(
            self._title, Qt.TextElideMode.ElideRight, int(avail_w)
        )
        painter.drawText(
            QRectF(14, 8, avail_w, 24),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_title,
        )

        return self._plot_rect(), border, text_col, muted

    def _draw_x_labels(self, painter: QPainter, plot: QRectF, muted: QColor) -> None:
        pts = self._overview.points
        n = len(pts)
        if n == 0:
            return
        lbl_font = QFont(self.font())
        lbl_font.setPointSizeF(8.0)
        painter.setFont(lbl_font)
        step_px = plot.width() / max(1, n)
        stride = 1 if step_px >= 42 else (2 if step_px >= 22 else 3)

        for i, pt in enumerate(pts):
            if i % stride != 0 and i != n - 1 and i != self._hover_idx:
                continue
            cx = self._slot_center_x(i, n, plot)
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText) if i == self._hover_idx else muted)
            painter.drawText(
                QRectF(cx - 24.0, plot.bottom() + 4.0, 48.0, 22.0),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                pt.date_label,
            )

    def _draw_empty_state(self, painter: QPainter, plot: QRectF, muted: QColor) -> None:
        painter.setPen(muted)
        fnt = QFont(self.font())
        fnt.setPointSizeF(9.5)
        painter.setFont(fnt)
        painter.drawText(plot, int(Qt.AlignmentFlag.AlignCenter), t("eff.empty"))


class EfficiencyTrendChart(_BaseChartCard):
    """Dual-axis trend line chart: €/km (left, blue) and €/Work Hour (right, amber)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(t("eff.chart.trend_title"), min_height=235, right_margin=60.0, parent=parent)

    def _tooltip_for_point(self, pt: ShiftEfficiencyPoint) -> str:
        return (
            f"<b>{pt.full_date}</b><br>"
            f"{t('eff.metric.eur_km')}: <b>{_fmt_eur(pt.eur_per_km)}/km</b><br>"
            f"{t('eff.metric.eur_hour')}: <b>{_fmt_eur(pt.eur_per_work_hour)}/h</b><br>"
            f"{t('eff.metric.sales')}: {_fmt_eur(pt.total_sales)}  ·  {_fmt_km(pt.vehicle_km)}<br>"
            f"{t('eff.metric.work')}: {format_duration(pt.work_ms)}  ·  {pt.rides_count} {t('eff.rides_word')}"
        )

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        legend = [
            (t("eff.legend.eur_km"), _COL_BLUE, True),
            (t("eff.legend.eur_hour"), _COL_AMBER, True),
        ]
        plot, border, _text_col, muted = self._draw_card_frame(painter, legend)
        pts = self._overview.points
        if not pts:
            self._draw_empty_state(painter, plot, muted)
            return

        max_km = _nice_upper_bound(max((p.eur_per_km for p in pts), default=0.0), default_max=3.0)
        max_hr = _nice_upper_bound(max((p.eur_per_work_hour for p in pts), default=0.0), default_max=50.0)

        # Horizontal gridlines + Left (€/km) & Right (€/h) tick labels
        grid_col = QColor(border)
        grid_col.setAlpha(75)
        ax_font = QFont(self.font())
        ax_font.setPointSizeF(8.0)
        painter.setFont(ax_font)

        for step in range(5):
            frac = step / 4.0
            y = plot.bottom() - frac * plot.height()
            painter.setPen(QPen(grid_col, 1.0, Qt.PenStyle.DashLine if step > 0 else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

            painter.setPen(_COL_BLUE)
            painter.drawText(
                QRectF(4, y - 9, plot.left() - 10, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{_fmt_num(max_km * frac, 2)} €",
            )
            painter.setPen(_COL_AMBER)
            painter.drawText(
                QRectF(plot.right() + 6, y - 9, self.width() - plot.right() - 10, 18),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                f"{_fmt_num(max_hr * frac, 0)} €",
            )

        # Dashed weighted average baselines
        if self._overview.avg_eur_per_km > 0:
            avg_y = plot.bottom() - min(1.0, self._overview.avg_eur_per_km / max_km) * plot.height()
            c = QColor(_COL_BLUE)
            c.setAlpha(120)
            painter.setPen(QPen(c, 1.2, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(plot.left(), avg_y), QPointF(plot.right(), avg_y))

        if self._overview.avg_eur_per_work_hour > 0:
            avg_y = plot.bottom() - min(1.0, self._overview.avg_eur_per_work_hour / max_hr) * plot.height()
            c = QColor(_COL_AMBER)
            c.setAlpha(120)
            painter.setPen(QPen(c, 1.2, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(plot.left(), avg_y), QPointF(plot.right(), avg_y))

        n = len(pts)
        # Hover vertical band
        if 0 <= self._hover_idx < n:
            hx = self._slot_center_x(self._hover_idx, n, plot)
            hc = QColor(border)
            hc.setAlpha(120)
            painter.setPen(QPen(hc, 1.2, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(hx, plot.top()), QPointF(hx, plot.bottom()))

        # Series coordinates
        km_coords = [
            QPointF(
                self._slot_center_x(i, n, plot),
                plot.bottom() - min(1.0, p.eur_per_km / max_km) * plot.height(),
            )
            for i, p in enumerate(pts)
        ]
        hr_coords = [
            QPointF(
                self._slot_center_x(i, n, plot),
                plot.bottom() - min(1.0, p.eur_per_work_hour / max_hr) * plot.height(),
            )
            for i, p in enumerate(pts)
        ]

        # Draw polylines
        for coords, color in ((km_coords, _COL_BLUE), (hr_coords, _COL_AMBER)):
            if len(coords) >= 2:
                path = QPainterPath(coords[0])
                for pt_c in coords[1:]:
                    path.lineTo(pt_c)
                painter.setPen(QPen(color, 2.4))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)

            # Data point markers
            for i, pt_c in enumerate(coords):
                r = 5.5 if i == self._hover_idx else 3.8
                painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Base), 1.5))
                painter.setBrush(color)
                painter.drawEllipse(pt_c, r, r)

        self._draw_x_labels(painter, plot, muted)


class SalesVolumeChart(_BaseChartCard):
    """Stacked bar chart per shift: Cash (bottom, green) + Invoice (top, blue) + km tag."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(t("eff.chart.sales_title"), min_height=225, parent=parent)

    def _tooltip_for_point(self, pt: ShiftEfficiencyPoint) -> str:
        return (
            f"<b>{pt.full_date}</b><br>"
            f"{t('eff.metric.sales')}: <b>{_fmt_eur(pt.total_sales)}</b><br>"
            f"• {t('eff.legend.invoice')}: {_fmt_eur(pt.invoice_sales)}<br>"
            f"• {t('eff.legend.cash')}: {_fmt_eur(pt.cash_sales)}<br>"
            f"{t('eff.metric.km')}: {_fmt_km(pt.vehicle_km)}  ·  {pt.rides_count} {t('eff.rides_word')}"
        )

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        legend = [
            (t("eff.legend.invoice"), _COL_BLUE, False),
            (t("eff.legend.cash"), _COL_GREEN, False),
        ]
        plot, border, text_col, muted = self._draw_card_frame(painter, legend)
        pts = self._overview.points
        if not pts:
            self._draw_empty_state(painter, plot, muted)
            return

        max_sales = _nice_upper_bound(max((p.total_sales for p in pts), default=0.0), default_max=200.0)

        grid_col = QColor(border)
        grid_col.setAlpha(75)
        ax_font = QFont(self.font())
        ax_font.setPointSizeF(8.0)
        painter.setFont(ax_font)

        for step in range(5):
            frac = step / 4.0
            y = plot.bottom() - frac * plot.height()
            painter.setPen(QPen(grid_col, 1.0, Qt.PenStyle.DashLine if step > 0 else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(muted)
            painter.drawText(
                QRectF(4, y - 9, plot.left() - 10, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{_fmt_num(max_sales * frac, 0)} €",
            )

        # Average sales dashed line
        if self._overview.avg_sales_per_shift > 0:
            avg_y = plot.bottom() - min(1.0, self._overview.avg_sales_per_shift / max_sales) * plot.height()
            c = QColor(text_col)
            c.setAlpha(110)
            painter.setPen(QPen(c, 1.2, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(plot.left(), avg_y), QPointF(plot.right(), avg_y))

        n = len(pts)
        slot_w = plot.width() / max(1, n)
        bar_w = min(44.0, max(10.0, slot_w * 0.62))

        for i, pt in enumerate(pts):
            cx = self._slot_center_x(i, n, plot)
            left = cx - bar_w / 2.0

            if i == self._hover_idx:
                hi = QColor(border)
                hi.setAlpha(45)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hi)
                painter.drawRect(QRectF(cx - slot_w / 2.0, plot.top(), slot_w, plot.height()))

            cash_h = (pt.cash_sales / max_sales) * plot.height()
            inv_h = (pt.invoice_sales / max_sales) * plot.height()

            y_cur = plot.bottom()
            if cash_h > 0.5:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_COL_GREEN)
                painter.drawRect(QRectF(left, y_cur - cash_h, bar_w, cash_h))
                y_cur -= cash_h

            if inv_h > 0.5:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_COL_BLUE)
                painter.drawRect(QRectF(left, y_cur - inv_h, bar_w, inv_h))
                y_cur -= inv_h

            # Show compact km label above bars when bars have breathing room
            if pt.vehicle_km > 0 and (slot_w >= 46 or i == self._hover_idx):
                painter.setPen(text_col if i == self._hover_idx else muted)
                painter.drawText(
                    QRectF(cx - 30.0, max(plot.top() - 2.0, y_cur - 15.0), 60.0, 14.0),
                    int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom),
                    f"{round(pt.vehicle_km)} km",
                )

        self._draw_x_labels(painter, plot, muted)


class HoursUtilizationChart(_BaseChartCard):
    """Stacked bar chart per shift: Work Hours (Lohnstunden, teal) vs Readiness (amber)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(t("eff.chart.hours_title"), min_height=225, parent=parent)

    def _tooltip_for_point(self, pt: ShiftEfficiencyPoint) -> str:
        return (
            f"<b>{pt.full_date}</b><br>"
            f"• {t('eff.legend.work')}: <b>{format_duration(pt.work_ms)}</b> ({_fmt_num(pt.productive_pct, 0)}%)<br>"
            f"• {t('eff.legend.readiness')}: {format_duration(pt.readiness_ms)}<br>"
            f"• {t('pdf.shift.break_lbl')}: {format_duration(pt.break_ms)}<br>"
            f"{t('eff.metric.total_shift')}: {format_duration(pt.total_ms)}"
        )

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        legend = [
            (t("eff.legend.work"), _COL_TEAL, False),
            (t("eff.legend.readiness"), _COL_AMBER, False),
        ]
        plot, border, text_col, muted = self._draw_card_frame(painter, legend)
        pts = self._overview.points
        if not pts:
            self._draw_empty_state(painter, plot, muted)
            return

        max_h = _nice_upper_bound(
            max((p.work_hours + p.readiness_hours for p in pts), default=0.0),
            default_max=10.0,
        )

        grid_col = QColor(border)
        grid_col.setAlpha(75)
        ax_font = QFont(self.font())
        ax_font.setPointSizeF(8.0)
        painter.setFont(ax_font)

        for step in range(5):
            frac = step / 4.0
            y = plot.bottom() - frac * plot.height()
            painter.setPen(QPen(grid_col, 1.0, Qt.PenStyle.DashLine if step > 0 else Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(muted)
            painter.drawText(
                QRectF(4, y - 9, plot.left() - 10, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{_fmt_num(max_h * frac, 1)} h",
            )

        n = len(pts)
        slot_w = plot.width() / max(1, n)
        bar_w = min(44.0, max(10.0, slot_w * 0.62))

        for i, pt in enumerate(pts):
            cx = self._slot_center_x(i, n, plot)
            left = cx - bar_w / 2.0

            if i == self._hover_idx:
                hi = QColor(border)
                hi.setAlpha(45)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hi)
                painter.drawRect(QRectF(cx - slot_w / 2.0, plot.top(), slot_w, plot.height()))

            work_h_px = (pt.work_hours / max_h) * plot.height()
            rdy_h_px = (pt.readiness_hours / max_h) * plot.height()

            y_cur = plot.bottom()
            if work_h_px > 0.5:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_COL_TEAL)
                painter.drawRect(QRectF(left, y_cur - work_h_px, bar_w, work_h_px))
                y_cur -= work_h_px

            if rdy_h_px > 0.5:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_COL_AMBER)
                painter.drawRect(QRectF(left, y_cur - rdy_h_px, bar_w, rdy_h_px))
                y_cur -= rdy_h_px

            if (pt.work_ms + pt.readiness_ms) > 0 and (slot_w >= 48 or i == self._hover_idx):
                painter.setPen(text_col if i == self._hover_idx else muted)
                painter.drawText(
                    QRectF(cx - 26.0, max(plot.top() - 2.0, y_cur - 15.0), 52.0, 14.0),
                    int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom),
                    f"{_fmt_num(pt.productive_pct, 0)}%",
                )

        self._draw_x_labels(painter, plot, muted)


class EfficiencyView(QWidget):
    """Driver-scoped Efficiency dashboard showing KPIs and charts for up to last 20 shifts."""

    MAX_SHIFTS = 20

    def __init__(self, db: TdaDatabase, current_user: UserAccount, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.current_user = current_user
        self._overview = EfficiencyOverview()

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Top control bar
        bar = QHBoxLayout()
        self.subtitle_label = QLabel("", self)
        self.subtitle_label.setStyleSheet("font-weight: bold; font-size: 13px;")
        bar.addWidget(self.subtitle_label)
        bar.addStretch(1)

        if self.current_user.is_admin:
            bar.addWidget(QLabel(f"{t('eff.driver_filter')}"))
            self.emp_filter: QComboBox | None = QComboBox(self)
            self.emp_filter.currentIndexChanged.connect(self.refresh)
            bar.addWidget(self.emp_filter)
        else:
            self.emp_filter = None

        refresh_btn = QPushButton(t("eff.refresh"), self)
        refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(refresh_btn)
        root.addLayout(bar)

        # Scrollable dashboard body
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        content = QWidget(scroll)
        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(2, 2, 6, 8)
        c_lay.setSpacing(12)

        # Row of 4 KPI cards
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self.card_eur_km = _KpiCard(t("eff.card.eur_km"), "#2563eb", content)
        self.card_eur_hr = _KpiCard(t("eff.card.eur_hour"), "#d97706", content)
        self.card_sales = _KpiCard(t("eff.card.sales"), "#16a34a", content)
        self.card_hours = _KpiCard(t("eff.card.hours"), "#0d9488", content)
        for card in (self.card_eur_km, self.card_eur_hr, self.card_sales, self.card_hours):
            kpi_row.addWidget(card, 1)
        c_lay.addLayout(kpi_row)

        # Interactive charts
        self.trend_chart = EfficiencyTrendChart(content)
        c_lay.addWidget(self.trend_chart)

        bottom_charts = QHBoxLayout()
        bottom_charts.setSpacing(10)
        self.sales_chart = SalesVolumeChart(content)
        self.hours_chart = HoursUtilizationChart(content)
        bottom_charts.addWidget(self.sales_chart, 1)
        bottom_charts.addWidget(self.hours_chart, 1)
        c_lay.addLayout(bottom_charts)

        c_lay.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        self._populate_admin_emp_filter()
        self.refresh()

    def _populate_admin_emp_filter(self) -> None:
        if self.emp_filter is None:
            return
        cur = self.emp_filter.currentData()
        self.emp_filter.blockSignals(True)
        self.emp_filter.clear()
        self.emp_filter.addItem(t("common.all_drivers"), None)
        for emp in self.db.list_employees(include_inactive=True):
            self.emp_filter.addItem(emp.display_name, emp.uuid)
        if cur:
            idx = self.emp_filter.findData(cur)
            if idx >= 0:
                self.emp_filter.setCurrentIndex(idx)
        self.emp_filter.blockSignals(False)

    def _active_employee_uuid(self) -> str | None:
        if self.current_user.is_admin:
            chosen = self.emp_filter.currentData() if self.emp_filter else None
            return str(chosen) if chosen else None
        return self.current_user.employee_uuid

    def refresh(self) -> None:
        if self.emp_filter is not None and self.emp_filter.count() == 0:
            self._populate_admin_emp_filter()

        emp_uuid = self._active_employee_uuid()
        raw_shifts = self.db.list_shifts(
            employee_uuid=emp_uuid,
            include_disqualified=False,
        )
        # Load full shifts with events for the newest MAX_SHIFTS shifts
        full_shifts = []
        for sh in raw_shifts[: self.MAX_SHIFTS]:
            loaded = self.db.get_shift_with_events(sh.uuid)
            if loaded is not None:
                full_shifts.append(loaded)

        ov = compute_efficiency_overview(full_shifts, limit=self.MAX_SHIFTS)
        self._overview = ov

        if ov.shift_count == 0:
            self.subtitle_label.setText(t("eff.subtitle_empty", max_n=self.MAX_SHIFTS))
            self.card_eur_km.set_data("—", t("eff.no_data_sub"))
            self.card_eur_hr.set_data("—", t("eff.no_data_sub"))
            self.card_sales.set_data("—", t("eff.no_data_sub"))
            self.card_hours.set_data("—", t("eff.no_data_sub"))
        else:
            self.subtitle_label.setText(
                t("eff.subtitle", n=ov.shift_count, max_n=self.MAX_SHIFTS)
            )
            self.card_eur_km.set_data(
                f"{_fmt_eur(ov.avg_eur_per_km)} / km" if ov.total_vehicle_km > 0 else "—",
                t(
                    "eff.card.eur_km_sub",
                    total_km=_fmt_km(ov.total_vehicle_km),
                    avg_km=_fmt_km(ov.avg_km_per_shift),
                ),
            )
            self.card_eur_hr.set_data(
                f"{_fmt_eur(ov.avg_eur_per_work_hour)} / h" if ov.total_work_ms > 0 else "—",
                t(
                    "eff.card.eur_hour_sub",
                    work=format_duration(ov.total_work_ms),
                    rides=ov.total_rides,
                ),
            )
            self.card_sales.set_data(
                _fmt_eur(ov.total_sales),
                t(
                    "eff.card.sales_sub",
                    inv=_fmt_eur(ov.total_invoice),
                    cash=_fmt_eur(ov.total_cash),
                    avg=_fmt_eur(ov.avg_sales_per_shift),
                ),
            )
            self.card_hours.set_data(
                f"{_fmt_num(ov.productive_pct, 1)} %" if (ov.total_work_ms + ov.total_readiness_ms) > 0 else "—",
                t(
                    "eff.card.hours_sub",
                    work=format_duration(ov.total_work_ms),
                    rdy=format_duration(ov.total_readiness_ms),
                    rdy_pct=_fmt_num(ov.readiness_pct, 1),
                ),
            )

        self.trend_chart.set_overview(ov)
        self.sales_chart.set_overview(ov)
        self.hours_chart.set_overview(ov)
