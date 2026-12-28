"""Driver efficiency analytics across the most recent shifts (up to 20 shifts)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from tda_office.core.models import Shift
from tda_office.core.shift_calc import calculate_shift_summary


@dataclass
class ShiftEfficiencyPoint:
    """Efficiency metrics for a single shift."""

    shift_uuid: str
    start_time: int
    date_label: str  # Short label for chart X-axis, e.g. "23.12."
    full_date: str  # Full date for tooltips, e.g. "23.12.2026"
    work_ms: int
    readiness_ms: int
    break_ms: int
    total_ms: int
    cash_sales: float
    invoice_sales: float
    total_sales: float
    vehicle_km: float
    rides_count: int
    eur_per_km: float
    eur_per_work_hour: float
    productive_pct: float

    @property
    def work_hours(self) -> float:
        return self.work_ms / 3_600_000.0

    @property
    def readiness_hours(self) -> float:
        return self.readiness_ms / 3_600_000.0


@dataclass
class EfficiencyOverview:
    """Aggregated efficiency summary + chronological per-shift points (max 20)."""

    points: list[ShiftEfficiencyPoint] = field(default_factory=list)
    shift_count: int = 0
    total_sales: float = 0.0
    total_cash: float = 0.0
    total_invoice: float = 0.0
    avg_sales_per_shift: float = 0.0
    total_vehicle_km: float = 0.0
    avg_km_per_shift: float = 0.0
    total_rides: int = 0
    total_work_ms: int = 0
    total_readiness_ms: int = 0
    total_break_ms: int = 0
    avg_eur_per_km: float = 0.0
    avg_eur_per_work_hour: float = 0.0
    productive_pct: float = 0.0
    readiness_pct: float = 0.0


def compute_efficiency_overview(
    shifts: list[Shift],
    limit: int = 20,
) -> EfficiencyOverview:
    """Compute efficiency KPIs & chronological series for up to `limit` latest valid shifts.

    Disqualified and soft-deleted shifts are automatically excluded.
    """
    valid = [
        sh
        for sh in shifts
        if sh.deleted_at is None and sh.status != "DISQUALIFIED"
    ]
    # Take the most recent `limit` shifts, then order chronologically (oldest -> newest)
    valid.sort(key=lambda s: (s.start_time, s.uuid), reverse=True)
    selected = list(reversed(valid[: max(1, int(limit))]))

    if not selected:
        return EfficiencyOverview()

    points: list[ShiftEfficiencyPoint] = []
    total_cash = 0.0
    total_invoice = 0.0
    total_km = 0.0
    total_rides = 0
    total_work_ms = 0
    total_readiness_ms = 0
    total_break_ms = 0

    for sh in selected:
        summary = calculate_shift_summary(sh)
        dt = datetime.fromtimestamp(sh.start_time / 1000.0)
        cash = float(summary.sum_collected)
        inv = float(summary.sum_invoice_worth)
        sales = cash + inv

        # Prefer vehicle odometer km; fall back to taximeter total km if odometer was not entered
        km = float(summary.vehicle_km) if summary.vehicle_km > 0 else float(summary.clock_km)
        if km < 0:
            km = 0.0

        work_ms = max(0, int(summary.wage_hours_ms))
        rdy_ms = max(0, int(summary.readiness_ms))
        brk_ms = max(0, int(summary.break_ms))
        tot_ms = max(0, int(summary.total_duration_ms))

        work_h = work_ms / 3_600_000.0
        eur_per_km = (sales / km) if km > 0 else 0.0
        eur_per_h = (sales / work_h) if work_h > 0 else 0.0
        active_span = work_ms + rdy_ms
        prod_pct = (work_ms / active_span * 100.0) if active_span > 0 else 0.0

        points.append(
            ShiftEfficiencyPoint(
                shift_uuid=sh.uuid,
                start_time=sh.start_time,
                date_label=dt.strftime("%d.%m."),
                full_date=dt.strftime("%d.%m.%Y"),
                work_ms=work_ms,
                readiness_ms=rdy_ms,
                break_ms=brk_ms,
                total_ms=tot_ms,
                cash_sales=cash,
                invoice_sales=inv,
                total_sales=sales,
                vehicle_km=km,
                rides_count=summary.logged_taxi_count,
                eur_per_km=eur_per_km,
                eur_per_work_hour=eur_per_h,
                productive_pct=prod_pct,
            )
        )

        total_cash += cash
        total_invoice += inv
        total_km += km
        total_rides += summary.logged_taxi_count
        total_work_ms += work_ms
        total_readiness_ms += rdy_ms
        total_break_ms += brk_ms

    n = len(points)
    total_sales = total_cash + total_invoice
    total_work_h = total_work_ms / 3_600_000.0
    total_active_ms = total_work_ms + total_readiness_ms

    return EfficiencyOverview(
        points=points,
        shift_count=n,
        total_sales=total_sales,
        total_cash=total_cash,
        total_invoice=total_invoice,
        avg_sales_per_shift=total_sales / n,
        total_vehicle_km=total_km,
        avg_km_per_shift=total_km / n,
        total_rides=total_rides,
        total_work_ms=total_work_ms,
        total_readiness_ms=total_readiness_ms,
        total_break_ms=total_break_ms,
        avg_eur_per_km=(total_sales / total_km) if total_km > 0 else 0.0,
        avg_eur_per_work_hour=(total_sales / total_work_h) if total_work_h > 0 else 0.0,
        productive_pct=(total_work_ms / total_active_ms * 100.0) if total_active_ms > 0 else 0.0,
        readiness_pct=(total_readiness_ms / total_active_ms * 100.0) if total_active_ms > 0 else 0.0,
    )
