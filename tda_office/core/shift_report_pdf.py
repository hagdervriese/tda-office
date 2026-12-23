"""Paginated pure-Qt 6 A4 Shift Report (Schichtabrechnung) PDF generator.

Matches the visual blueprint of `vorlage-bericht.ods`:
- Repeated header on every page with `Seite k / N` indicator + date + Company/Driver/Vehicle
- Full-width stretched Counters table + readable Times summary on Page 1
- Chronological log (Shift Start, Rides, Breaks, Readiness, Wait, Shift End) with visual gaps
- Automatic pagination based on measured entry height (1 page if it fits, 2+ pages otherwise)
- Pinned summary footer at the bottom of every page (page subtotals + grand total when N > 1)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tda_office.core.i18n import (
    format_duration,
    get_language,
    label_event_type,
    t,
)
from tda_office.core.models import Shift
from tda_office.core.shift_calc import calculate_shift_summary


@dataclass
class ReportEntry:
    """One chronological visual block in the shift log."""

    time_text: str
    headline: str
    sublines: list[str]
    invoice_amount: float = 0.0  # Taximeter job worth (Invoice rides)
    cash_amount: float = 0.0  # Actual collected cash (Cash / FixedPrice / Deposits)
    is_boundary: bool = False  # Shift start / end
    is_interval: bool = False  # Break / Readiness / Wait


@dataclass
class ReportPage:
    """One paginated A4 page with its entries and page subtotals."""

    page_number: int
    total_pages: int
    entries: list[ReportEntry]
    page_invoice_sum: float
    page_cash_sum: float


def _fmt_eur(amount: float) -> str:
    """Format currency using locale decimal separator (German comma, English dot)."""
    if get_language() == "de":
        return f"{amount:,.2f} €".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"{amount:,.2f} €"


def _fmt_km(val: float, both_zero: bool = False) -> str:
    if both_zero:
        return "—"
    if abs(val - round(val)) < 0.005:
        return f"{val:.0f}"
    if get_language() == "de":
        return f"{val:.1f}".replace(".", ",")
    return f"{val:.1f}"


def _fmt_distance_km(distance_meters: float) -> str:
    """Format ride distance in km with 1 decimal place using locale separator."""
    km = distance_meters / 1000.0
    if get_language() == "de":
        return f"{km:.1f}".replace(".", ",") + "\u00a0km"
    return f"{km:.1f}\u00a0km"


def _fmt_hm(ms: int | None) -> str:
    if not ms:
        return "—"
    return datetime.fromtimestamp(ms / 1000.0).strftime("%H:%M")


def build_report_entries(shift: Shift) -> list[ReportEntry]:
    """Build the ordered chronological list of printable blocks for a Shift."""
    entries: list[ReportEntry] = [
        ReportEntry(
            time_text=_fmt_hm(shift.start_time),
            headline=t("pdf.shift.start"),
            sublines=[],
            is_boundary=True,
        )
    ]

    active_events = sorted(
        [e for e in shift.events if e.deleted_at is None],
        key=lambda e: (e.start_time, e.uuid),
    )

    for ev in active_events:
        if ev.type == "TAXI" and ev.ride_data is not None:
            rd = ev.ride_data
            customer = rd.passenger.strip() or t("shifts.ev.walkin")
            if rd.payer.strip():
                headline = f"{customer}, {rd.payer.strip()}"
            else:
                headline = customer

            sublines: list[str] = []
            start_addr = rd.start.strip() or "—"
            dest_addr = rd.destination.strip() or "—"
            route_line = f"{start_addr} → {dest_addr}"
            if ev.distance_meters > 0:
                route_line += f": {_fmt_distance_km(ev.distance_meters)}"
            sublines.append(route_line)

            for ws in rd.wait_stops:
                ws_end = ws.end_time if ws.end_time is not None else ev.end_time
                ws_line = t(
                    "shifts.ev.wait_stop_fmt",
                    start=_fmt_hm(ws.start_time),
                    end=_fmt_hm(ws_end),
                    dur=format_duration(ws.duration_ms(ws_end)),
                )
                if ws.location.strip():
                    ws_line = f"{ws_line} · {ws.location.strip()}"
                sublines.append(ws_line)

            extras: list[str] = []
            if rd.wait_time_seconds >= 30 and not rd.wait_stops:
                extras.append(
                    t("shifts.ev.wait_fmt", dur=format_duration(rd.wait_time_seconds * 1000))
                )
            if rd.deposit > 0:
                extras.append(t("shifts.ev.deposit_fmt", amount=_fmt_eur(rd.deposit)))
            if rd.is_bulky:
                extras.append(t("preorders.bulky_tag"))
            if ev.note.strip() and ev.note.strip() != rd.passenger.strip():
                extras.append(ev.note.strip())
            if extras:
                sublines.append(" · ".join(extras))

            if rd.type_payment == "Invoice":
                inv_amt = float(rd.clock_price)
                cash_amt = float(rd.deposit)
            else:
                inv_amt = 0.0
                cash_amt = float(rd.paid_price) + float(rd.deposit)

            entries.append(
                ReportEntry(
                    time_text=_fmt_hm(ev.start_time),
                    headline=headline,
                    sublines=sublines,
                    invoice_amount=inv_amt,
                    cash_amount=cash_amt,
                )
            )
        else:
            dur_str = format_duration(max(0, ev.end_time - ev.start_time))
            label = label_event_type(ev.type)
            headline = f"→ {_fmt_hm(ev.end_time)}    {label}: {dur_str}"
            sublines = [ev.note.strip()] if ev.note.strip() else []
            entries.append(
                ReportEntry(
                    time_text=_fmt_hm(ev.start_time),
                    headline=headline,
                    sublines=sublines,
                    is_interval=True,
                )
            )

    if shift.end_time is not None:
        entries.append(
            ReportEntry(
                time_text=_fmt_hm(shift.end_time),
                headline=t("pdf.shift.end"),
                sublines=[],
                is_boundary=True,
            )
        )
    return entries


def _estimate_entry_mm(entry: ReportEntry) -> float:
    """Estimate vertical height in millimeters for one entry + visual gap."""
    # Main line (~4.4 mm) + each subline (~3.9 mm) + vertical padding + blank separator gap
    lines = 1 + len(entry.sublines)
    # Extra allowance if a route line is very long (> 68 chars -> likely wraps to 2 lines)
    for sub in entry.sublines:
        if len(sub) > 68:
            lines += 1
    return 2.6 + lines * 4.2 + 2.6


def paginate_shift_entries(
    entries: list[ReportEntry],
    first_page_body_mm: float = 158.0,
    next_page_body_mm: float = 198.0,
) -> list[ReportPage]:
    """Split entries cleanly across A4 pages based on available vertical space."""
    if not entries:
        return [ReportPage(1, 1, [], 0.0, 0.0)]

    # First pass assuming 1 page (smaller footer: 1 row instead of N+1 rows)
    total_h = sum(_estimate_entry_mm(e) for e in entries)
    if total_h <= first_page_body_mm + 10.0:
        inv = sum(e.invoice_amount for e in entries)
        cash = sum(e.cash_amount for e in entries)
        return [ReportPage(1, 1, list(entries), inv, cash)]

    # Multi-page split (reserve a bit more footer space for page rows + grand total)
    chunks: list[list[ReportEntry]] = []
    current: list[ReportEntry] = []
    used = 0.0
    limit = first_page_body_mm - 6.0

    for entry in entries:
        h = _estimate_entry_mm(entry)
        if current and used + h > limit:
            chunks.append(current)
            current = [entry]
            used = h
            limit = next_page_body_mm - 6.0
        else:
            current.append(entry)
            used += h

    if current:
        chunks.append(current)

    total_pages = len(chunks)
    pages: list[ReportPage] = []
    for idx, ch in enumerate(chunks, start=1):
        pages.append(
            ReportPage(
                page_number=idx,
                total_pages=total_pages,
                entries=ch,
                page_invoice_sum=sum(e.invoice_amount for e in ch),
                page_cash_sum=sum(e.cash_amount for e in ch),
            )
        )
    return pages


def export_shift_report_pdf(output_path: Path, shift: Shift) -> Path:
    """Render a Shift Report (Schichtabrechnung) to a paginated A4 vector PDF via Qt 6."""
    from PySide6.QtCore import QMarginsF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QPageLayout, QPageSize, QPainter, QPen
    from PySide6.QtPrintSupport import QPrinter

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    summary = calculate_shift_summary(shift)
    entries = build_report_entries(shift)
    pages = paginate_shift_entries(entries)
    grand_invoice = sum(p.page_invoice_sum for p in pages)
    grand_cash = sum(p.page_cash_sum for p in pages)

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(out))
    printer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(14.0, 14.0, 14.0, 14.0),
            QPageLayout.Unit.Millimeter,
        )
    )

    painter = QPainter(printer)
    try:
        dpi = float(printer.resolution())
        mm_to_px = dpi / 25.4
        page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
        w = float(page_rect.width())
        h = float(page_rect.height())

        def mm(val: float) -> float:
            return val * mm_to_px

        font_family = "Noto Sans"
        f_title = QFont(font_family, 14, QFont.Weight.Bold)
        f_date = QFont(font_family, 12, QFont.Weight.Bold)
        f_meta_lbl = QFont(font_family, 9.5, QFont.Weight.Bold)
        f_meta_val = QFont(font_family, 9.5, QFont.Weight.Normal)
        f_tbl_hdr = QFont(font_family, 8.5, QFont.Weight.Bold)
        f_tbl_cell = QFont(font_family, 9.0, QFont.Weight.Normal)
        f_tbl_bold = QFont(font_family, 9.0, QFont.Weight.Bold)
        f_entry_main = QFont(font_family, 9.5, QFont.Weight.Bold)
        f_entry_sub = QFont(font_family, 8.5, QFont.Weight.Normal)
        f_footer_note = QFont(font_family, 7.5, QFont.Weight.Normal)

        c_black = QColor("#111111")
        c_muted = QColor("#555555")
        c_border = QColor("#222222")
        c_light_line = QColor("#cccccc")
        c_hdr_bg = QColor("#eef1f5")
        c_total_bg = QColor("#f6f8fa")
        c_warn_bg = QColor("#fff4e5")
        c_warn_border = QColor("#d97706")

        pen_dark = QPen(c_border, mm(0.35))
        pen_thin = QPen(c_border, mm(0.20))
        pen_light = QPen(c_light_line, mm(0.18))

        shift_date_str = datetime.fromtimestamp(shift.start_time / 1000.0).strftime("%d.%m.%Y")
        generated_str = datetime.now().strftime("%d.%m.%Y %H:%M")

        def draw_cell(
            x: float,
            y: float,
            cw: float,
            ch: float,
            text: str,
            font: QFont,
            align: Qt.AlignmentFlag,
            bg: QColor | None = None,
            pen: QPen = pen_thin,
            color: QColor = c_black,
            pad_x: float = 2.0,
        ) -> None:
            rect = QRectF(x, y, cw, ch)
            if bg is not None:
                painter.fillRect(rect, bg)
            painter.setPen(pen)
            painter.drawRect(rect)
            painter.setFont(font)
            painter.setPen(color)
            inner = QRectF(x + mm(pad_x), y, cw - mm(pad_x * 2), ch)
            painter.drawText(inner, int(align | Qt.AlignmentFlag.AlignVCenter), text)

        for idx, page in enumerate(pages):
            if idx > 0:
                printer.newPage()

            y = 0.0

            # --- 1. REPEATED PAGE HEADER ---
            title_h = mm(8.0)
            painter.setFont(f_title)
            painter.setPen(c_black)
            title_txt = t(
                "pdf.shift.page_title", page=page.page_number, total=page.total_pages
            )
            painter.drawText(
                QRectF(0, y, w * 0.72, title_h),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                title_txt,
            )

            painter.setFont(f_date)
            painter.drawText(
                QRectF(w * 0.72, y, w * 0.28, title_h),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                shift_date_str,
            )
            y += title_h + mm(1.2)

            painter.setPen(pen_dark)
            painter.drawLine(int(0), int(y), int(w), int(y))
            y += mm(3.0)

            # Meta rows: Firma, Fahrer, Fahrzeug
            driver_str = " ".join(
                p for p in (shift.driver_id.strip(), shift.driver_name.strip()) if p
            ) or "—"
            meta_rows = [
                (t("pdf.shift.company"), shift.company_name.strip() or "—"),
                (t("pdf.shift.driver"), driver_str),
                (t("pdf.shift.vehicle"), shift.vehicle_number.strip() or "—"),
            ]
            lbl_w = mm(24.0)
            row_h = mm(5.2)
            for lbl, val in meta_rows:
                painter.setFont(f_meta_lbl)
                painter.setPen(c_black)
                painter.drawText(
                    QRectF(0, y, lbl_w, row_h),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    lbl,
                )
                painter.setFont(f_meta_val)
                painter.drawText(
                    QRectF(lbl_w, y, w - lbl_w, row_h),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    val,
                )
                y += row_h

            if shift.status == "DISQUALIFIED":
                y += mm(1.5)
                banner_h = mm(6.5)
                rect = QRectF(0, y, w, banner_h)
                painter.fillRect(rect, c_warn_bg)
                painter.setPen(QPen(c_warn_border, mm(0.35)))
                painter.drawRect(rect)
                painter.setFont(f_tbl_bold)
                painter.setPen(c_black)
                painter.drawText(
                    QRectF(mm(2.5), y, w - mm(5.0), banner_h),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    t(
                        "pdf.shift.disqualified_note",
                        reason=shift.disqualified_reason or "—",
                    ),
                )
                y += banner_h

            y += mm(3.0)

            # --- 2. COUNTERS + TIMES BLOCK (PAGE 1 ONLY, FULL PRINTABLE WIDTH) ---
            if page.page_number == 1:
                # 7 stretched columns spanning 100% of printable width `w`
                col_ratios = [0.11, 0.145, 0.145, 0.145, 0.11, 0.175, 0.17]
                col_ws = [w * r for r in col_ratios]
                xs: list[float] = [0.0]
                for cw in col_ws[:-1]:
                    xs.append(xs[-1] + cw)

                ch = mm(5.8)

                # Group header row (Zähler | Fahrzeug | Taxameter [span 4] | Schicht)
                draw_cell(xs[0], y, col_ws[0], ch, t("pdf.shift.counters"), f_tbl_hdr, Qt.AlignmentFlag.AlignLeft, c_hdr_bg)
                draw_cell(xs[1], y, col_ws[1], ch, t("pdf.shift.veh_grp"), f_tbl_hdr, Qt.AlignmentFlag.AlignCenter, c_hdr_bg)
                draw_cell(xs[2], y, sum(col_ws[2:6]), ch, t("pdf.shift.taximeter_grp"), f_tbl_hdr, Qt.AlignmentFlag.AlignCenter, c_hdr_bg)
                draw_cell(xs[6], y, col_ws[6], ch, t("pdf.shift.shift_grp"), f_tbl_hdr, Qt.AlignmentFlag.AlignCenter, c_hdr_bg)
                y += ch

                # Sub-header row
                sub_hdrs = [
                    "",
                    t("pdf.shift.col_total"),
                    t("pdf.shift.col_total"),
                    t("pdf.shift.col_used"),
                    t("pdf.shift.col_rides"),
                    t("pdf.shift.col_revenue"),
                    t("pdf.shift.col_time"),
                ]
                for ci, sh_lbl in enumerate(sub_hdrs):
                    draw_cell(xs[ci], y, col_ws[ci], ch, sh_lbl, f_tbl_hdr, Qt.AlignmentFlag.AlignCenter, c_hdr_bg)
                y += ch

                veh_zero = shift.vehicle_counter_start == 0 and shift.vehicle_counter_end == 0
                clk_zero = shift.clock_counter_start == 0 and shift.clock_counter_end == 0
                used_zero = shift.clock_counter_used_start == 0 and shift.clock_counter_used_end == 0
                rides_zero = shift.rides_counter_start == 0 and shift.rides_counter_end == 0
                price_zero = shift.price_counter_start == 0 and shift.price_counter_end == 0

                counter_rows = [
                    (
                        t("shifts.detail.row_end"),
                        _fmt_km(shift.vehicle_counter_end, veh_zero),
                        _fmt_km(shift.clock_counter_end, clk_zero),
                        _fmt_km(shift.clock_counter_used_end, used_zero),
                        "—" if rides_zero else str(shift.rides_counter_end),
                        "—" if price_zero else _fmt_eur(shift.price_counter_end),
                        _fmt_hm(shift.end_time),
                        False,
                    ),
                    (
                        t("shifts.detail.row_start"),
                        _fmt_km(shift.vehicle_counter_start, veh_zero),
                        _fmt_km(shift.clock_counter_start, clk_zero),
                        _fmt_km(shift.clock_counter_used_start, used_zero),
                        "—" if rides_zero else str(shift.rides_counter_start),
                        "—" if price_zero else _fmt_eur(shift.price_counter_start),
                        _fmt_hm(shift.start_time),
                        False,
                    ),
                    (
                        t("shifts.detail.row_total"),
                        _fmt_km(summary.vehicle_km, veh_zero),
                        _fmt_km(summary.clock_km, clk_zero),
                        _fmt_km(summary.clock_used_km, used_zero),
                        "—" if rides_zero else str(summary.rides_counter_diff),
                        "—" if price_zero else _fmt_eur(summary.price_counter_diff),
                        format_duration(summary.total_duration_ms),
                        True,
                    ),
                ]

                for r_vals in counter_rows:
                    is_bold = r_vals[-1]
                    font_use = f_tbl_bold if is_bold else f_tbl_cell
                    bg_use = c_total_bg if is_bold else None
                    for ci in range(7):
                        align = (
                            Qt.AlignmentFlag.AlignLeft
                            if ci == 0
                            else Qt.AlignmentFlag.AlignRight
                        )
                        draw_cell(xs[ci], y, col_ws[ci], ch, str(r_vals[ci]), font_use, align, bg_use)
                    y += ch

                y += mm(2.5)

                # Times summary strip (Pause | Bereitschaft | Lohnstunden)
                times_h = mm(6.8)
                t_parts = [
                    (t("pdf.shift.times_label"), w * 0.13, True),
                    (f"{t('pdf.shift.break_lbl')}: {format_duration(summary.break_ms)}", w * 0.28, False),
                    (f"{t('pdf.shift.readiness_lbl')}: {format_duration(summary.readiness_ms)}", w * 0.30, False),
                    (f"{t('pdf.shift.wage_lbl')}: {format_duration(summary.wage_hours_ms)}", w * 0.29, True),
                ]
                tx = 0.0
                for txt, tw, bold in t_parts:
                    draw_cell(
                        tx,
                        y,
                        tw,
                        times_h,
                        txt,
                        f_tbl_bold if bold else f_tbl_cell,
                        Qt.AlignmentFlag.AlignLeft,
                        c_total_bg,
                    )
                    tx += tw
                y += times_h + mm(3.5)

            # --- 3. PINNED BOTTOM SUMMARY FOOTER GEOMETRY ---
            footer_rows_count = 1 if page.total_pages == 1 else (page.total_pages + 1)
            footer_row_h = mm(6.2)
            meta_note_h = mm(5.0)
            footer_block_h = footer_rows_count * footer_row_h + mm(2.0) + meta_note_h
            footer_top_y = h - footer_block_h

            # --- 4. CHRONOLOGICAL LOG TABLE (STRETCHED TO FOOTER TOP) ---
            log_col_ws = [w * 0.11, w * 0.59, w * 0.15, w * 0.15]
            lx = [0.0, log_col_ws[0], log_col_ws[0] + log_col_ws[1], log_col_ws[0] + log_col_ws[1] + log_col_ws[2]]
            hdr_h = mm(6.2)

            log_hdrs = [
                (t("pdf.shift.log_time"), Qt.AlignmentFlag.AlignLeft),
                (t("pdf.shift.log_desc"), Qt.AlignmentFlag.AlignLeft),
                (t("pdf.shift.log_invoice"), Qt.AlignmentFlag.AlignRight),
                (t("pdf.shift.log_cash"), Qt.AlignmentFlag.AlignRight),
            ]
            for ci, (lbl, align) in enumerate(log_hdrs):
                draw_cell(lx[ci], y, log_col_ws[ci], hdr_h, lbl, f_tbl_hdr, align, c_hdr_bg)
            y += hdr_h

            body_top = y
            body_bottom = footer_top_y - mm(2.0)

            # Outer border + vertical column separators for the whole log body box
            painter.setPen(pen_thin)
            painter.drawRect(QRectF(0, body_top, w, max(mm(10.0), body_bottom - body_top)))
            for col_x in lx[1:]:
                painter.drawLine(int(col_x), int(body_top), int(col_x), int(body_bottom))

            cur_y = body_top + mm(2.0)
            for ei, entry in enumerate(page.entries):
                if cur_y >= body_bottom - mm(4.0):
                    break

                # Measure wrapped text height for headline & sublines
                desc_w = log_col_ws[1] - mm(4.0)
                painter.setFont(f_entry_main if not entry.is_interval else f_tbl_cell)
                fm_main = painter.fontMetrics()
                main_rect = fm_main.boundingRect(
                    QRectF(0, 0, desc_w, mm(20.0)).toRect(),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                    entry.headline,
                )
                main_h = max(float(fm_main.height()), float(main_rect.height()))

                painter.setFont(f_entry_sub)
                fm_sub = painter.fontMetrics()
                sub_heights: list[float] = []
                for sub in entry.sublines:
                    sr = fm_sub.boundingRect(
                        QRectF(0, 0, desc_w, mm(24.0)).toRect(),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                        sub,
                    )
                    sub_heights.append(max(float(fm_sub.height()), float(sr.height())))

                block_h = main_h + sum(sub_heights) + mm(0.8 * len(sub_heights))

                # Time
                painter.setFont(f_tbl_bold if entry.is_boundary else f_tbl_cell)
                painter.setPen(c_black)
                painter.drawText(
                    QRectF(lx[0] + mm(2.0), cur_y, log_col_ws[0] - mm(4.0), main_h),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                    entry.time_text,
                )

                # Headline
                painter.setFont(f_entry_main if not entry.is_interval else f_tbl_cell)
                painter.setPen(c_black)
                painter.drawText(
                    QRectF(lx[1] + mm(2.0), cur_y, desc_w, main_h + mm(1.0)),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                    entry.headline,
                )

                # Amounts (Rechnung & Bar/Kassiert)
                painter.setFont(f_tbl_cell)
                if entry.invoice_amount > 0:
                    painter.setPen(c_black)
                    painter.drawText(
                        QRectF(lx[2] + mm(2.0), cur_y, log_col_ws[2] - mm(4.0), main_h),
                        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
                        _fmt_eur(entry.invoice_amount),
                    )
                if entry.cash_amount > 0:
                    painter.setPen(c_black)
                    painter.drawText(
                        QRectF(lx[3] + mm(2.0), cur_y, log_col_ws[3] - mm(4.0), main_h),
                        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
                        _fmt_eur(entry.cash_amount),
                    )

                # Sublines (Route, Wait/Deposit/Note)
                sub_y = cur_y + main_h + mm(0.6)
                painter.setFont(f_entry_sub)
                for si, (sub, sh_px) in enumerate(zip(entry.sublines, sub_heights)):
                    painter.setPen(c_black if si == 0 else c_muted)
                    painter.drawText(
                        QRectF(lx[1] + mm(2.0), sub_y, desc_w, sh_px + mm(0.8)),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                        sub,
                    )
                    sub_y += sh_px + mm(0.6)

                cur_y += block_h + mm(2.0)

                # Subtle separator line + visual breathing room between entries
                if ei < len(page.entries) - 1 and cur_y < body_bottom - mm(2.0):
                    painter.setPen(pen_light)
                    painter.drawLine(int(mm(1.5)), int(cur_y), int(w - mm(1.5)), int(cur_y))
                    cur_y += mm(2.2)

            # --- 5. PINNED PAGE FOOTER SUMMARY TABLE ---
            fy = footer_top_y
            label_w = log_col_ws[0] + log_col_ws[1]
            if page.total_pages == 1:
                draw_cell(
                    0.0,
                    fy,
                    label_w,
                    footer_row_h,
                    t("pdf.shift.summary_single"),
                    f_tbl_bold,
                    Qt.AlignmentFlag.AlignRight,
                    c_total_bg,
                    pen_dark,
                )
                draw_cell(
                    lx[2],
                    fy,
                    log_col_ws[2],
                    footer_row_h,
                    _fmt_eur(grand_invoice),
                    f_tbl_bold,
                    Qt.AlignmentFlag.AlignRight,
                    c_total_bg,
                    pen_dark,
                )
                draw_cell(
                    lx[3],
                    fy,
                    log_col_ws[3],
                    footer_row_h,
                    _fmt_eur(grand_cash),
                    f_tbl_bold,
                    Qt.AlignmentFlag.AlignRight,
                    c_total_bg,
                    pen_dark,
                )
                fy += footer_row_h
            else:
                for p_item in pages:
                    is_this = p_item.page_number == page.page_number
                    fnt = f_tbl_bold if is_this else f_tbl_cell
                    bg = c_hdr_bg if is_this else None
                    draw_cell(
                        0.0,
                        fy,
                        label_w,
                        footer_row_h,
                        t(
                            "pdf.shift.summary_page",
                            page=p_item.page_number,
                            total=page.total_pages,
                        ),
                        fnt,
                        Qt.AlignmentFlag.AlignRight,
                        bg,
                        pen_thin,
                    )
                    draw_cell(
                        lx[2],
                        fy,
                        log_col_ws[2],
                        footer_row_h,
                        _fmt_eur(p_item.page_invoice_sum),
                        fnt,
                        Qt.AlignmentFlag.AlignRight,
                        bg,
                        pen_thin,
                    )
                    draw_cell(
                        lx[3],
                        fy,
                        log_col_ws[3],
                        footer_row_h,
                        _fmt_eur(p_item.page_cash_sum),
                        fnt,
                        Qt.AlignmentFlag.AlignRight,
                        bg,
                        pen_thin,
                    )
                    fy += footer_row_h

                # Grand total row
                draw_cell(
                    0.0,
                    fy,
                    label_w,
                    footer_row_h,
                    t("pdf.shift.summary_total"),
                    f_tbl_bold,
                    Qt.AlignmentFlag.AlignRight,
                    c_total_bg,
                    pen_dark,
                )
                draw_cell(
                    lx[2],
                    fy,
                    log_col_ws[2],
                    footer_row_h,
                    _fmt_eur(grand_invoice),
                    f_tbl_bold,
                    Qt.AlignmentFlag.AlignRight,
                    c_total_bg,
                    pen_dark,
                )
                draw_cell(
                    lx[3],
                    fy,
                    log_col_ws[3],
                    footer_row_h,
                    _fmt_eur(grand_cash),
                    f_tbl_bold,
                    Qt.AlignmentFlag.AlignRight,
                    c_total_bg,
                    pen_dark,
                )
                fy += footer_row_h

            # Subtle generated/status footnote at very bottom
            fy += mm(1.5)
            painter.setFont(f_footer_note)
            painter.setPen(c_muted)
            foot_txt = t("pdf.shift.footnote", printed=generated_str)
            if shift.is_sent and shift.sent_at:
                sent_str = datetime.fromtimestamp(shift.sent_at / 1000.0).strftime("%d.%m.%Y %H:%M")
                foot_txt += f"  ·  {t('pdf.shift.footnote_sent', when=sent_str)}"
            painter.drawText(
                QRectF(0, fy, w, meta_note_h),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                foot_txt,
            )
    finally:
        painter.end()

    return out
