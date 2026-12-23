"""Shift duration, counter, revenue, and automatic sanity-check calculations."""

from __future__ import annotations

from dataclasses import dataclass, field

from tda_office.core.models import Shift


@dataclass
class ShiftSanityWarning:
    """A structured counter or data-quality warning for a Shift."""

    code: str
    params: dict[str, object] = field(default_factory=dict)


@dataclass
class ShiftSummary:
    """Computed counters, durations, revenue breakdown, and sanity checks for a Shift."""

    total_duration_ms: int
    break_ms: int
    readiness_ms: int
    waittime_ms: int
    net_working_ms: int  # total - break
    wage_hours_ms: int  # total - break - readiness (matches vorlage-bericht.ods Lohnstunden)
    vehicle_km: float
    clock_km: float
    clock_used_km: float
    rides_counter_diff: int
    price_counter_diff: float
    logged_taxi_count: int
    sum_clock_price: float
    sum_paid_price: float  # Cash paid + FixedPrice paid (Invoice is always 0.0)
    sum_deposit: float
    sum_collected: float  # Actual driver-collected cash: sum_paid_price + sum_deposit
    sum_cash_paid: float
    sum_fixed_paid: float
    sum_invoice_worth: float  # Taximeter job-worth reference for Invoice rides (not collected!)
    sum_distance_meters: float
    warnings: list[ShiftSanityWarning] = field(default_factory=list)

    @property
    def total_hours(self) -> float:
        return self.total_duration_ms / 3_600_000.0

    @property
    def break_hours(self) -> float:
        return self.break_ms / 3_600_000.0

    @property
    def readiness_hours(self) -> float:
        return self.readiness_ms / 3_600_000.0

    @property
    def wage_hours(self) -> float:
        return self.wage_hours_ms / 3_600_000.0


def calculate_shift_summary(shift: Shift) -> ShiftSummary:
    """Compute shift totals and flag discrepancies between taximeter counters and logged events."""
    active_events = [e for e in shift.events if e.deleted_at is None]

    end_ref = shift.end_time if shift.end_time is not None else max(
        (e.end_time for e in active_events), default=shift.start_time
    )
    total_ms = max(0, int(end_ref - shift.start_time))

    break_ms = 0
    readiness_ms = 0
    waittime_ms = 0
    logged_taxi_count = 0
    sum_clock_price = 0.0
    sum_paid_price = 0.0
    sum_deposit = 0.0
    sum_cash_paid = 0.0
    sum_fixed_paid = 0.0
    sum_invoice_worth = 0.0
    sum_distance_meters = 0.0
    missing_addr_count = 0

    for ev in active_events:
        dur = max(0, int(ev.end_time - ev.start_time))
        sum_distance_meters += max(0.0, float(ev.distance_meters))
        if ev.type == "BREAK":
            break_ms += dur
        elif ev.type == "READINESS":
            readiness_ms += dur
        elif ev.type == "WAITTIME":
            waittime_ms += dur
        elif ev.type == "TAXI":
            logged_taxi_count += 1
            rd = ev.ride_data
            if rd is not None:
                sum_clock_price += float(rd.clock_price)
                sum_deposit += float(rd.deposit)
                if rd.type_payment == "Invoice":
                    # Paid price is always 0.0 for Invoice rides; clock_price is job-worth reference
                    sum_invoice_worth += float(rd.clock_price)
                else:
                    sum_paid_price += float(rd.paid_price)
                    if rd.type_payment == "Cash":
                        sum_cash_paid += float(rd.paid_price)
                    elif rd.type_payment == "FixedPrice":
                        sum_fixed_paid += float(rd.paid_price)
                if not rd.start.strip() or not rd.destination.strip():
                    missing_addr_count += 1
            else:
                missing_addr_count += 1

    net_working_ms = max(0, total_ms - break_ms)
    wage_hours_ms = max(0, total_ms - break_ms - readiness_ms)

    vehicle_km = float(shift.vehicle_counter_end - shift.vehicle_counter_start)
    clock_km = float(shift.clock_counter_end - shift.clock_counter_start)
    clock_used_km = float(shift.clock_counter_used_end - shift.clock_counter_used_start)
    rides_diff = int(shift.rides_counter_end - shift.rides_counter_start)
    price_diff = float(shift.price_counter_end - shift.price_counter_start)

    warnings: list[ShiftSanityWarning] = []

    if shift.end_time is None:
        warnings.append(ShiftSanityWarning("ACTIVE_SHIFT"))

    if shift.end_time is not None and shift.vehicle_counter_start > 0 and shift.vehicle_counter_end == 0:
        warnings.append(ShiftSanityWarning("MISSING_END_COUNTERS"))
    elif any(
        diff < -0.01
        for diff, end_val in (
            (vehicle_km, shift.vehicle_counter_end),
            (clock_km, shift.clock_counter_end),
            (clock_used_km, shift.clock_counter_used_end),
            (float(rides_diff), float(shift.rides_counter_end)),
            (price_diff, shift.price_counter_end),
        )
        if end_val > 0
    ):
        warnings.append(ShiftSanityWarning("NEGATIVE_COUNTER"))

    if shift.rides_counter_end > 0 and rides_diff >= 0 and rides_diff != logged_taxi_count:
        warnings.append(
            ShiftSanityWarning(
                "RIDES_MISMATCH",
                {"counter": rides_diff, "logged": logged_taxi_count},
            )
        )

    if shift.price_counter_end > 0 and price_diff >= 0 and abs(price_diff - sum_clock_price) > 0.50:
        warnings.append(
            ShiftSanityWarning(
                "PRICE_MISMATCH",
                {"counter": f"{price_diff:.2f}", "logged": f"{sum_clock_price:.2f}"},
            )
        )

    if missing_addr_count > 0:
        warnings.append(
            ShiftSanityWarning("MISSING_ADDRESSES", {"count": missing_addr_count})
        )

    # Time & duration plausibility checks (60s boundary grace for Android clock jitter)
    if total_ms > 0 and (break_ms + readiness_ms) > total_ms + 60_000:
        warnings.append(
            ShiftSanityWarning(
                "DURATION_EXCEEDS_SHIFT",
                {"used_ms": break_ms + readiness_ms, "total_ms": total_ms},
            )
        )

    outside_count = 0
    for ev in active_events:
        if ev.start_time < shift.start_time - 60_000:
            outside_count += 1
        elif shift.end_time is not None and ev.end_time > shift.end_time + 60_000:
            outside_count += 1
    if outside_count > 0:
        warnings.append(ShiftSanityWarning("EVENT_OUTSIDE_SHIFT", {"count": outside_count}))

    sorted_evs = sorted(active_events, key=lambda e: (e.start_time, e.end_time))
    overlap_count = 0
    for idx in range(1, len(sorted_evs)):
        prev_ev = sorted_evs[idx - 1]
        cur_ev = sorted_evs[idx]
        if cur_ev.start_time < prev_ev.end_time - 60_000:
            overlap_count += 1
    if overlap_count > 0:
        warnings.append(ShiftSanityWarning("OVERLAPPING_EVENTS", {"count": overlap_count}))

    return ShiftSummary(
        total_duration_ms=total_ms,
        break_ms=break_ms,
        readiness_ms=readiness_ms,
        waittime_ms=waittime_ms,
        net_working_ms=net_working_ms,
        wage_hours_ms=wage_hours_ms,
        vehicle_km=vehicle_km,
        clock_km=clock_km,
        clock_used_km=clock_used_km,
        rides_counter_diff=rides_diff,
        price_counter_diff=price_diff,
        logged_taxi_count=logged_taxi_count,
        sum_clock_price=sum_clock_price,
        sum_paid_price=sum_paid_price,
        sum_deposit=sum_deposit,
        sum_collected=sum_paid_price + sum_deposit,
        sum_cash_paid=sum_cash_paid,
        sum_fixed_paid=sum_fixed_paid,
        sum_invoice_worth=sum_invoice_worth,
        sum_distance_meters=sum_distance_meters,
        warnings=warnings,
    )
