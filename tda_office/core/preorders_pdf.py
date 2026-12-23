"""Pure-Qt A4 PDF generator for scheduled Pre-Orders (Vorbestellungen), EN & DE localized."""

from __future__ import annotations

import html
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from tda_office.core.i18n import (
    label_payment,
    label_preorder_status,
    label_vehicle,
    t,
    weekday_name,
)
from tda_office.core.models import Employee, PreOrder


def _esc(text: str) -> str:
    return html.escape(text or "")


def _format_day_heading(d: date) -> str:
    return f"{weekday_name(d.weekday())}, {d.strftime('%d.%m.%Y')}"


def build_preorders_html(
    orders: list[PreOrder],
    start_date: date,
    end_date: date,
    employees_by_uuid: dict[str, Employee] | None = None,
    company_name: str = "",
    scope_label: str = "",
    generated_at: datetime | None = None,
) -> str:
    """Build print-ready A4 HTML for a list of Pre-Orders within [start_date, end_date]."""
    emp_map = employees_by_uuid or {}
    gen = generated_at or datetime.now()

    if start_date == end_date:
        span_text = start_date.strftime("%d.%m.%Y")
    else:
        span_text = f"{start_date.strftime('%d.%m.%Y')} – {end_date.strftime('%d.%m.%Y')}"

    grouped: dict[date, list[PreOrder]] = defaultdict(list)
    for order in sorted(orders, key=lambda o: (o.pickup_time, o.passenger.lower())):
        dt = datetime.fromtimestamp(order.pickup_time / 1000.0)
        grouped[dt.date()].append(order)

    meta_parts: list[str] = []
    if company_name.strip():
        meta_parts.append(f"<b>{_esc(t('pdf.preorders.company'))}</b> {_esc(company_name.strip())}")
    if scope_label.strip():
        meta_parts.append(f"<b>{_esc(t('pdf.preorders.scope'))}</b> {_esc(scope_label.strip())}")
    count_str = (
        t("preorders.count_one") if len(orders) == 1 else t("preorders.count_many", n=len(orders))
    )
    meta_parts.append(f"<b>{_esc(t('pdf.preorders.total'))}</b> {_esc(count_str)}")
    meta_parts.append(
        f"<b>{_esc(t('pdf.preorders.printed'))}</b> {gen.strftime('%d.%m.%Y %H:%M')}"
    )
    meta_html = " &nbsp;&middot;&nbsp; ".join(meta_parts)

    sections: list[str] = []
    if not grouped:
        sections.append(f"<p class='empty'>{_esc(t('pdf.preorders.empty'))}</p>")
    else:
        for day in sorted(grouped.keys()):
            day_orders = grouped[day]
            rows_html: list[str] = []
            for order in day_orders:
                dt = datetime.fromtimestamp(order.pickup_time / 1000.0)
                time_str = dt.strftime("%H:%M")

                if order.status == "COMPLETED":
                    check_mark = "&#9745;"  # ☑
                    row_cls = "done"
                elif order.status == "CANCELLED":
                    check_mark = "&#10005;"  # ✕
                    row_cls = "cancelled"
                else:
                    check_mark = "&#9744;"  # ☐
                    row_cls = ""

                cust_lines: list[str] = []
                title = order.passenger.strip() or t("pdf.preorders.no_passenger")
                if order.payer.strip():
                    cust_lines.append(
                        f"<b>{_esc(title)}</b> <span class='muted'>({_esc(order.payer.strip())})</span>"
                    )
                else:
                    cust_lines.append(f"<b>{_esc(title)}</b>")
                if order.phone.strip():
                    cust_lines.append(f"{_esc(t('pdf.preorders.tel'))} {_esc(order.phone.strip())}")
                if order.notes.strip():
                    cust_lines.append(
                        f"<span class='note'>{_esc(t('pdf.preorders.note'))} {_esc(order.notes.strip())}</span>"
                    )

                start_txt = _esc(order.start_address.strip() or "—")
                dest_txt = _esc(order.destination_address.strip() or "—")
                route_html = (
                    f"<b>{_esc(t('pdf.preorders.from'))}</b> {start_txt}<br/>"
                    f"<b>{_esc(t('pdf.preorders.to'))}</b> {dest_txt}"
                )

                info_lines: list[str] = [f"<b>{_esc(label_payment(order.type_payment))}</b>"]
                if order.type_vehicle != "Taxi":
                    info_lines.append(_esc(label_vehicle(order.type_vehicle)))
                if order.is_bulky:
                    info_lines.append(f"<b>{_esc(t('pdf.preorders.bulky'))}</b>")
                if order.employee_uuid and order.employee_uuid in emp_map:
                    info_lines.append(
                        f"<span class='muted'>{_esc(emp_map[order.employee_uuid].display_name)}</span>"
                    )
                if order.status != "OPEN":
                    info_lines.append(
                        f"<span class='muted'>[{_esc(label_preorder_status(order.status))}]</span>"
                    )

                rows_html.append(
                    f"<tr class='{row_cls}'>"
                    f"<td class='col-check'>{check_mark}</td>"
                    f"<td class='col-time'><b>{time_str}</b></td>"
                    f"<td class='col-cust'>{'<br/>'.join(cust_lines)}</td>"
                    f"<td class='col-route'>{route_html}</td>"
                    f"<td class='col-info'>{'<br/>'.join(info_lines)}</td>"
                    f"</tr>"
                )

            sections.append(
                f"<h2>{_esc(_format_day_heading(day))} "
                f"<span class='day-count'>({len(day_orders)})</span></h2>"
                "<table>"
                "<thead><tr>"
                "<th class='col-check'>&#10003;</th>"
                f"<th class='col-time'>{_esc(t('pdf.preorders.col_time'))}</th>"
                f"<th class='col-cust'>{_esc(t('pdf.preorders.col_cust'))}</th>"
                f"<th class='col-route'>{_esc(t('pdf.preorders.col_route'))}</th>"
                f"<th class='col-info'>{_esc(t('pdf.preorders.col_info'))}</th>"
                "</tr></thead>"
                f"<tbody>{''.join(rows_html)}</tbody>"
                "</table>"
            )

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
  body {{
    font-family: "Noto Sans", "DejaVu Sans", sans-serif;
    font-size: 9.5pt;
    color: #111111;
  }}
  h1 {{
    font-size: 16pt;
    margin: 0 0 4px 0;
    color: #111111;
  }}
  .subtitle {{
    font-size: 11pt;
    font-weight: bold;
    color: #2b3340;
    margin: 0 0 6px 0;
  }}
  .meta {{
    font-size: 8.5pt;
    color: #444444;
    border-bottom: 1.5px solid #222222;
    padding-bottom: 6px;
    margin-bottom: 12px;
  }}
  h2 {{
    font-size: 11pt;
    margin: 14px 0 6px 0;
    padding: 4px 6px;
    background-color: #eef2f6;
    border-left: 3px solid #2b3340;
  }}
  .day-count {{
    font-weight: normal;
    color: #555555;
    font-size: 9.5pt;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    margin-bottom: 10px;
  }}
  th {{
    background-color: #f4f6f8;
    border: 1px solid #888888;
    padding: 5px 6px;
    text-align: left;
    font-size: 8.5pt;
  }}
  td {{
    border: 1px solid #aaaaaa;
    padding: 6px 6px;
    vertical-align: top;
  }}
  .col-check {{ width: 5%; text-align: center; font-size: 12pt; }}
  .col-time  {{ width: 10%; white-space: nowrap; font-size: 10.5pt; }}
  .col-cust  {{ width: 32%; }}
  .col-route {{ width: 37%; }}
  .col-info  {{ width: 16%; font-size: 8.5pt; }}
  .muted {{ color: #555555; }}
  .note {{ color: #222222; font-style: italic; }}
  tr.cancelled td {{ color: #777777; text-decoration: line-through; }}
  tr.done td {{ background-color: #f8fbf8; }}
  .empty {{ color: #555555; font-style: italic; margin-top: 20px; }}
</style>
</head>
<body>
  <h1>{_esc(t('pdf.preorders.title'))}</h1>
  <div class="subtitle">{_esc(t('pdf.preorders.timespan', span=span_text))}</div>
  <div class="meta">{meta_html}</div>
  {''.join(sections)}
</body>
</html>
"""


def export_preorders_pdf(
    output_path: Path,
    orders: list[PreOrder],
    start_date: date,
    end_date: date,
    employees_by_uuid: dict[str, Employee] | None = None,
    company_name: str = "",
    scope_label: str = "",
) -> Path:
    """Render Pre-Orders for [start_date, end_date] into a vector A4 PDF using Qt 6."""
    from PySide6.QtCore import QMarginsF
    from PySide6.QtGui import QPageLayout, QPageSize, QTextDocument
    from PySide6.QtPrintSupport import QPrinter

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    html_doc = build_preorders_html(
        orders=orders,
        start_date=start_date,
        end_date=end_date,
        employees_by_uuid=employees_by_uuid,
        company_name=company_name,
        scope_label=scope_label,
    )

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(out))
    printer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(12.0, 12.0, 12.0, 12.0),
            QPageLayout.Unit.Millimeter,
        )
    )

    doc = QTextDocument()
    doc.setHtml(html_doc)
    doc.print_(printer)
    return out
