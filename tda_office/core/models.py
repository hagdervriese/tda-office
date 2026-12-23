"""Domain models and SYNC-CONTRACT v1 JSON serializers."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

VALID_PAYMENT_TYPES = ("Cash", "FixedPrice", "Invoice")
VALID_VEHICLE_TYPES = ("Taxi", "TaxiBus", "WheelchairTaxi")
VALID_EVENT_TYPES = ("TAXI", "BREAK", "READINESS", "WAITTIME")
VALID_USER_ROLES = ("ADMIN", "DRIVER")
VALID_PREORDER_STATUSES = ("OPEN", "COMPLETED", "CANCELLED")
VALID_SHIFT_STATUSES = ("IMPORTED", "REVIEWED", "FINALIZED", "DISQUALIFIED")


def now_ms() -> int:
    """Return current UTC Unix timestamp in milliseconds."""
    return int(time.time() * 1000)


def new_uuid() -> str:
    """Generate a lowercase UUIDv4 string."""
    return str(uuid.uuid4())


class TdaOfficeError(Exception):
    """Base application error."""


class SyncError(TdaOfficeError):
    """Raised when LAN sync with TD-Assist fails."""

    def __init__(self, message: str, status_code: int | None = None, error_code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


@dataclass
class Address:
    """Contact / customer address matching SYNC-CONTRACT v1 AddressDto."""

    uuid: str = field(default_factory=new_uuid)
    first_name: str = ""
    last_name: str = ""
    postal_code: str = ""
    city: str = ""
    street: str = ""
    house_number: str = ""
    last_selected_date: int = field(default_factory=now_ms)
    updated_at: int = field(default_factory=now_ms)
    deleted_at: int | None = None

    @property
    def display_name(self) -> str:
        parts = [p for p in (self.last_name.strip(), self.first_name.strip()) if p]
        return ", ".join(parts) if parts else "(Unnamed)"

    @property
    def formatted_address(self) -> str:
        street_part = " ".join(p for p in (self.street.strip(), self.house_number.strip()) if p)
        city_part = " ".join(p for p in (self.postal_code.strip(), self.city.strip()) if p)
        return ", ".join(p for p in (street_part, city_part) if p)

    def to_dto(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "firstName": self.first_name,
            "lastName": self.last_name,
            "postalCode": self.postal_code,
            "city": self.city,
            "street": self.street,
            "houseNumber": self.house_number,
            "lastSelectedDate": int(self.last_selected_date),
            "updatedAt": int(self.updated_at),
            "deletedAt": int(self.deleted_at) if self.deleted_at is not None else None,
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any]) -> Address:
        uid = str(data.get("uuid") or "").strip()
        if not uid:
            raise ValueError("AddressDto is missing required 'uuid'.")
        deleted_raw = data.get("deletedAt")
        return cls(
            uuid=uid,
            first_name=str(data.get("firstName") or ""),
            last_name=str(data.get("lastName") or ""),
            postal_code=str(data.get("postalCode") or ""),
            city=str(data.get("city") or ""),
            street=str(data.get("street") or ""),
            house_number=str(data.get("houseNumber") or ""),
            last_selected_date=int(data.get("lastSelectedDate") or 0),
            updated_at=int(data.get("updatedAt") or 0),
            deleted_at=int(deleted_raw) if deleted_raw is not None else None,
        )


@dataclass
class RideTemplate:
    """Recurring ride template matching SYNC-CONTRACT v1 RideTemplateDto."""

    uuid: str = field(default_factory=new_uuid)
    template_name: str = ""
    payer: str = ""
    passenger: str = ""
    start_address: str = ""
    destination_address: str = ""
    type_payment: str = "Cash"
    updated_at: int = field(default_factory=now_ms)
    deleted_at: int | None = None

    def __post_init__(self) -> None:
        if self.type_payment not in VALID_PAYMENT_TYPES:
            self.type_payment = "Cash"

    def to_dto(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "templateName": self.template_name,
            "payer": self.payer,
            "passenger": self.passenger,
            "startAddress": self.start_address,
            "destinationAddress": self.destination_address,
            "typePayment": self.type_payment,
            "updatedAt": int(self.updated_at),
            "deletedAt": int(self.deleted_at) if self.deleted_at is not None else None,
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any]) -> RideTemplate:
        uid = str(data.get("uuid") or "").strip()
        if not uid:
            raise ValueError("RideTemplateDto is missing required 'uuid'.")
        payment = str(data.get("typePayment") or "Cash")
        if payment not in VALID_PAYMENT_TYPES:
            payment = "Cash"
        deleted_raw = data.get("deletedAt")
        return cls(
            uuid=uid,
            template_name=str(data.get("templateName") or ""),
            payer=str(data.get("payer") or ""),
            passenger=str(data.get("passenger") or ""),
            start_address=str(data.get("startAddress") or ""),
            destination_address=str(data.get("destinationAddress") or ""),
            type_payment=payment,
            updated_at=int(data.get("updatedAt") or 0),
            deleted_at=int(deleted_raw) if deleted_raw is not None else None,
        )


@dataclass
class ProfileInfo:
    """Cached driver/company profile and pricing plan from TD-Assist."""

    company_name: str = ""
    driver_name: str = ""
    driver_id: str = ""
    vehicle_number: str = ""
    currency: str = "EUR"
    pricing_plan: dict[str, Any] = field(default_factory=dict)
    updated_at: int = 0

    def to_dto(self) -> dict[str, Any]:
        return {
            "companyName": self.company_name,
            "driverName": self.driver_name,
            "driverId": self.driver_id,
            "vehicleNumber": self.vehicle_number,
            "currency": self.currency,
            "pricingPlan": self.pricing_plan,
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any], updated_at: int | None = None) -> ProfileInfo:
        plan = data.get("pricingPlan")
        return cls(
            company_name=str(data.get("companyName") or ""),
            driver_name=str(data.get("driverName") or ""),
            driver_id=str(data.get("driverId") or ""),
            vehicle_number=str(data.get("vehicleNumber") or ""),
            currency=str(data.get("currency") or "EUR"),
            pricing_plan=plan if isinstance(plan, dict) else {},
            updated_at=updated_at if updated_at is not None else now_ms(),
        )


@dataclass
class PingInfo:
    """Response from GET /api/v1/ping."""

    service: str
    api_version: int
    app_version: str
    server_time: int
    pairing_open: bool = False
    device_id: str = ""
    device_name: str = ""


@dataclass
class DiscoveredDevice:
    """A TD-Assist phone discovered via UDP broadcast or TCP LAN scan."""

    host: str
    http_port: int = 8080
    device_id: str = ""
    device_name: str = "TD-Assist"
    api_version: int = 1
    pairing_open: bool = False


@dataclass
class PairResult:
    """Result from POST /api/v1/pair during a 60-second pairing window."""

    host: str
    port: int
    sync_token: str
    device_id: str = ""
    device_name: str = ""
    app_version: str = ""
    driver_name: str = ""
    company_name: str = ""


@dataclass
class Employee:
    """Driver / employee contact record managed by the Admin."""

    uuid: str = field(default_factory=new_uuid)
    driver_id: str = ""
    first_name: str = ""
    last_name: str = ""
    phone: str = ""
    email: str = ""
    notes: str = ""
    active: bool = True
    created_at: int = field(default_factory=now_ms)
    updated_at: int = field(default_factory=now_ms)

    @property
    def display_name(self) -> str:
        name = ", ".join(p for p in (self.last_name.strip(), self.first_name.strip()) if p)
        if self.driver_id.strip() and name:
            return f"{self.driver_id.strip()} — {name}"
        return name or self.driver_id.strip() or "(Unnamed Employee)"


@dataclass
class UserAccount:
    """Local TDA-Office login account (`ADMIN` superuser or `DRIVER` linked to an Employee)."""

    uuid: str = field(default_factory=new_uuid)
    username: str = ""
    role: str = "DRIVER"  # "ADMIN" | "DRIVER"
    employee_uuid: str | None = None
    active: bool = True
    created_at: int = field(default_factory=now_ms)
    updated_at: int = field(default_factory=now_ms)

    @property
    def is_admin(self) -> bool:
        return self.role == "ADMIN"


@dataclass
class PairedDevice:
    """An allowed TD-Assist phone managed by Admin and assigned to an Employee."""

    uuid: str = field(default_factory=new_uuid)
    device_id: str = ""
    device_name: str = ""
    last_host: str = ""
    port: int = 8080
    sync_token: str = ""
    employee_uuid: str | None = None
    is_allowed: bool = True
    last_seen_at: int = 0
    last_directory_sync_at: int = 0
    last_local_directory_push_at: int = 0
    last_preorders_sync_at: int = 0
    last_local_preorders_push_at: int = 0
    last_shifts_sync_at: int = 0
    created_at: int = field(default_factory=now_ms)
    updated_at: int = field(default_factory=now_ms)

    @property
    def base_url(self) -> str:
        raw = self.last_host.strip()
        if not raw:
            return ""
        if raw.startswith(("http://", "https://")):
            return raw.rstrip("/")
        return f"http://{raw}:{int(self.port)}"

    @property
    def label(self) -> str:
        return self.device_name.strip() or self.last_host.strip() or self.device_id[:8]


@dataclass
class PreOrder:
    """Scheduled taxi pre-order (Vorbestellung), sync-ready for future TD-Assist reminders."""

    uuid: str = field(default_factory=new_uuid)
    pickup_time: int = field(default_factory=now_ms)
    passenger: str = ""
    phone: str = ""
    payer: str = ""
    start_address: str = ""
    destination_address: str = ""
    type_vehicle: str = "Taxi"
    type_payment: str = "Cash"
    is_bulky: bool = False
    reminder_minutes: int = 15
    status: str = "OPEN"  # "OPEN" | "COMPLETED" | "CANCELLED"
    employee_uuid: str | None = None
    notes: str = ""
    updated_at: int = field(default_factory=now_ms)
    deleted_at: int | None = None

    def __post_init__(self) -> None:
        if self.type_vehicle not in VALID_VEHICLE_TYPES:
            self.type_vehicle = "Taxi"
        if self.type_payment not in VALID_PAYMENT_TYPES:
            self.type_payment = "Cash"
        # Business rule: Invoice rides are billed by the office; driver never collects full paidPrice
        # (partial payments/co-pays are recorded separately in `deposit`).
        if self.type_payment == "Invoice":
            self.paid_price = 0.0
        if self.status not in VALID_PREORDER_STATUSES:
            self.status = "OPEN"
        self.reminder_minutes = max(0, int(self.reminder_minutes))

    def to_dto(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "pickupTime": int(self.pickup_time),
            "passenger": self.passenger,
            "phone": self.phone,
            "payer": self.payer,
            "startAddress": self.start_address,
            "destinationAddress": self.destination_address,
            "typeVehicle": self.type_vehicle,
            "typePayment": self.type_payment,
            "isBulky": bool(self.is_bulky),
            "reminderMinutes": int(self.reminder_minutes),
            "status": self.status,
            "employeeUuid": self.employee_uuid,
            "notes": self.notes,
            "updatedAt": int(self.updated_at),
            "deletedAt": int(self.deleted_at) if self.deleted_at is not None else None,
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any]) -> PreOrder:
        uid = str(data.get("uuid") or "").strip()
        if not uid:
            raise ValueError("PreOrderDto is missing required 'uuid'.")
        deleted_raw = data.get("deletedAt")
        emp_raw = data.get("employeeUuid")
        return cls(
            uuid=uid,
            pickup_time=int(data.get("pickupTime") or 0),
            passenger=str(data.get("passenger") or ""),
            phone=str(data.get("phone") or ""),
            payer=str(data.get("payer") or ""),
            start_address=str(data.get("startAddress") or ""),
            destination_address=str(data.get("destinationAddress") or ""),
            type_vehicle=str(data.get("typeVehicle") or "Taxi"),
            type_payment=str(data.get("typePayment") or "Cash"),
            is_bulky=bool(data.get("isBulky", False)),
            reminder_minutes=int(data.get("reminderMinutes") or 15),
            status=str(data.get("status") or "OPEN"),
            employee_uuid=str(emp_raw).strip() if emp_raw else None,
            notes=str(data.get("notes") or ""),
            updated_at=int(data.get("updatedAt") or 0),
            deleted_at=int(deleted_raw) if deleted_raw is not None else None,
        )


@dataclass
class DirectorySyncResult:
    """Summary returned after a two-way directory sync."""

    server_time: int
    addresses_sent: int = 0
    templates_sent: int = 0
    addresses_received: int = 0
    templates_received: int = 0
    addresses_applied_locally: int = 0
    templates_applied_locally: int = 0
    backup_path: str = ""
    profile: ProfileInfo | None = None


@dataclass
class PreOrdersSyncResult:
    """Summary returned after a two-way driver-scoped Pre-Orders sync."""

    server_time: int
    supported: bool = True
    preorders_sent: int = 0
    preorders_received: int = 0
    preorders_applied_locally: int = 0


@dataclass
class WaitStop:
    """One explicit customer-requested wait stop recorded during or at the end of a TAXI ride."""

    start_time: int
    end_time: int | None = None
    location: str = ""
    lat: float | None = None
    lng: float | None = None

    def duration_ms(self, reference_now_ms: int | None = None) -> int:
        if self.end_time is not None:
            return max(0, int(self.end_time) - int(self.start_time))
        if reference_now_ms is not None:
            return max(0, int(reference_now_ms) - int(self.start_time))
        return 0

    def duration_seconds(self, reference_now_ms: int | None = None) -> int:
        return self.duration_ms(reference_now_ms) // 1000

    def to_dto(self) -> dict[str, Any]:
        return {
            "startTime": int(self.start_time),
            "endTime": int(self.end_time) if self.end_time is not None else None,
            "location": self.location,
            "lat": self.lat,
            "lng": self.lng,
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any]) -> WaitStop:
        def _opt_float(val: Any) -> float | None:
            return float(val) if val is not None else None

        end_raw = data.get("endTime")
        return cls(
            start_time=int(data.get("startTime") or 0),
            end_time=int(end_raw) if end_raw is not None else None,
            location=str(data.get("location") or ""),
            lat=_opt_float(data.get("lat")),
            lng=_opt_float(data.get("lng")),
        )


@dataclass
class RideData:
    """Rich ride details embedded inside a TAXI ShiftEvent (SYNC-CONTRACT v1 §3.2)."""

    payer: str = ""
    passenger: str = ""
    start: str = ""
    destination: str = ""
    wait_time_seconds: int = 0
    type_vehicle: str = "Taxi"
    type_payment: str = "Cash"
    is_bulky: bool = False
    clock_price: float = 0.0
    paid_price: float = 0.0
    deposit: float = 0.0
    start_lat: float | None = None
    start_lng: float | None = None
    end_lat: float | None = None
    end_lng: float | None = None
    wait_stops: list[WaitStop] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.type_vehicle not in VALID_VEHICLE_TYPES:
            self.type_vehicle = "Taxi"
        if self.type_payment not in VALID_PAYMENT_TYPES:
            self.type_payment = "Cash"
        # Business rule: Invoice rides are billed by the office; driver never collects full paidPrice
        # (partial payments/co-pays are recorded separately in `deposit`).
        if self.type_payment == "Invoice":
            self.paid_price = 0.0

    def to_dto(self) -> dict[str, Any]:
        return {
            "payer": self.payer,
            "passenger": self.passenger,
            "start": self.start,
            "destination": self.destination,
            "waitTimeSeconds": int(self.wait_time_seconds),
            "typeVehicle": self.type_vehicle,
            "typePayment": self.type_payment,
            "isBulky": bool(self.is_bulky),
            "clockPrice": float(self.clock_price),
            "paidPrice": float(self.paid_price),
            "deposit": float(self.deposit),
            "startLat": self.start_lat,
            "startLng": self.start_lng,
            "endLat": self.end_lat,
            "endLng": self.end_lng,
            "waitStops": [ws.to_dto() for ws in self.wait_stops],
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any]) -> RideData:
        def _opt_float(val: Any) -> float | None:
            return float(val) if val is not None else None

        raw_stops = data.get("waitStops")
        stops: list[WaitStop] = []
        if isinstance(raw_stops, list):
            for item in raw_stops:
                if isinstance(item, dict):
                    stops.append(WaitStop.from_dto(item))

        return cls(
            payer=str(data.get("payer") or ""),
            passenger=str(data.get("passenger") or ""),
            start=str(data.get("start") or ""),
            destination=str(data.get("destination") or ""),
            wait_time_seconds=int(data.get("waitTimeSeconds") or 0),
            type_vehicle=str(data.get("typeVehicle") or "Taxi"),
            type_payment=str(data.get("typePayment") or "Cash"),
            is_bulky=bool(data.get("isBulky", False)),
            clock_price=float(data.get("clockPrice") or 0.0),
            paid_price=float(data.get("paidPrice") or 0.0),
            deposit=float(data.get("deposit") or 0.0),
            start_lat=_opt_float(data.get("startLat")),
            start_lng=_opt_float(data.get("startLng")),
            end_lat=_opt_float(data.get("endLat")),
            end_lng=_opt_float(data.get("endLng")),
            wait_stops=stops,
        )


@dataclass
class ShiftEvent:
    """Single chronological event inside a Shift (TAXI, BREAK, READINESS, WAITTIME)."""

    uuid: str = field(default_factory=new_uuid)
    shift_uuid: str = ""
    type: str = "TAXI"
    start_time: int = 0
    end_time: int = 0
    distance_meters: float = 0.0
    note: str = ""
    ride_data: RideData | None = None
    updated_at: int = field(default_factory=now_ms)
    deleted_at: int | None = None

    def to_dto(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "shiftUuid": self.shift_uuid,
            "type": self.type,
            "startTime": int(self.start_time),
            "endTime": int(self.end_time),
            "distanceMeters": float(self.distance_meters),
            "note": self.note,
            "updatedAt": int(self.updated_at),
            "deletedAt": int(self.deleted_at) if self.deleted_at is not None else None,
            "rideData": self.ride_data.to_dto() if self.ride_data is not None else None,
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any], default_shift_uuid: str = "") -> ShiftEvent:
        uid = str(data.get("uuid") or "").strip()
        if not uid:
            raise ValueError("ShiftEventDto is missing required 'uuid'.")
        rd_raw = data.get("rideData")
        ride_data = RideData.from_dto(rd_raw) if isinstance(rd_raw, dict) else None
        del_raw = data.get("deletedAt")
        return cls(
            uuid=uid,
            shift_uuid=str(data.get("shiftUuid") or default_shift_uuid).strip(),
            type=str(data.get("type") or "TAXI").upper(),
            start_time=int(data.get("startTime") or 0),
            end_time=int(data.get("endTime") or 0),
            distance_meters=float(data.get("distanceMeters") or 0.0),
            note=str(data.get("note") or ""),
            ride_data=ride_data,
            updated_at=int(data.get("updatedAt") or 0),
            deleted_at=int(del_raw) if del_raw is not None else None,
        )


@dataclass
class Shift:
    """Driver shift archive record with nested ShiftEvents (SYNC-CONTRACT v1 §3.2)."""

    uuid: str = field(default_factory=new_uuid)
    employee_uuid: str | None = None
    device_id: str | None = None
    start_time: int = 0
    end_time: int | None = None
    company_name: str = ""
    driver_name: str = ""
    driver_id: str = ""
    vehicle_number: str = ""
    vehicle_counter_start: float = 0.0
    vehicle_counter_end: float = 0.0
    clock_counter_start: float = 0.0
    clock_counter_end: float = 0.0
    clock_counter_used_start: float = 0.0
    clock_counter_used_end: float = 0.0
    rides_counter_start: int = 0
    rides_counter_end: int = 0
    price_counter_start: float = 0.0
    price_counter_end: float = 0.0
    status: str = "IMPORTED"  # "IMPORTED" | "REVIEWED" | "FINALIZED" | "DISQUALIFIED"
    is_sent: bool = False
    sent_at: int | None = None
    disqualified_at: int | None = None
    disqualified_reason: str = ""
    raw_json: str | None = None
    updated_at: int = field(default_factory=now_ms)
    deleted_at: int | None = None
    events: list[ShiftEvent] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.status not in VALID_SHIFT_STATUSES:
            self.status = "IMPORTED"

    def to_dto(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "startTime": int(self.start_time),
            "endTime": int(self.end_time) if self.end_time is not None else None,
            "companyName": self.company_name,
            "driverName": self.driver_name,
            "driverId": self.driver_id,
            "vehicleNumber": self.vehicle_number,
            "vehicleCounterStart": float(self.vehicle_counter_start),
            "vehicleCounterEnd": float(self.vehicle_counter_end),
            "clockCounterStart": float(self.clock_counter_start),
            "clockCounterEnd": float(self.clock_counter_end),
            "clockCounterUsedStart": float(self.clock_counter_used_start),
            "clockCounterUsedEnd": float(self.clock_counter_used_end),
            "ridesCounterStart": int(self.rides_counter_start),
            "ridesCounterEnd": int(self.rides_counter_end),
            "priceCounterStart": float(self.price_counter_start),
            "priceCounterEnd": float(self.price_counter_end),
            "updatedAt": int(self.updated_at),
            "deletedAt": int(self.deleted_at) if self.deleted_at is not None else None,
            "events": [e.to_dto() for e in self.events],
        }

    @classmethod
    def from_dto(cls, data: dict[str, Any]) -> Shift:
        uid = str(data.get("uuid") or "").strip()
        if not uid:
            raise ValueError("ShiftWithEventsDto is missing required 'uuid'.")
        end_raw = data.get("endTime")
        del_raw = data.get("deletedAt")
        raw_events = data.get("events") or []
        events = [
            ShiftEvent.from_dto(e, default_shift_uuid=uid)
            for e in raw_events
            if isinstance(e, dict)
        ]
        events.sort(key=lambda e: (e.start_time, e.uuid))
        return cls(
            uuid=uid,
            start_time=int(data.get("startTime") or 0),
            end_time=int(end_raw) if end_raw is not None else None,
            company_name=str(data.get("companyName") or ""),
            driver_name=str(data.get("driverName") or ""),
            driver_id=str(data.get("driverId") or ""),
            vehicle_number=str(data.get("vehicleNumber") or ""),
            vehicle_counter_start=float(data.get("vehicleCounterStart") or 0.0),
            vehicle_counter_end=float(data.get("vehicleCounterEnd") or 0.0),
            clock_counter_start=float(data.get("clockCounterStart") or 0.0),
            clock_counter_end=float(data.get("clockCounterEnd") or 0.0),
            clock_counter_used_start=float(data.get("clockCounterUsedStart") or 0.0),
            clock_counter_used_end=float(data.get("clockCounterUsedEnd") or 0.0),
            rides_counter_start=int(data.get("ridesCounterStart") or 0),
            rides_counter_end=int(data.get("ridesCounterEnd") or 0),
            price_counter_start=float(data.get("priceCounterStart") or 0.0),
            price_counter_end=float(data.get("priceCounterEnd") or 0.0),
            updated_at=int(data.get("updatedAt") or 0),
            deleted_at=int(del_raw) if del_raw is not None else None,
            events=events,
        )


@dataclass
class ShiftsSyncResult:
    """Summary returned after pulling Shifts from TD-Assist."""

    server_time: int
    supported: bool = True
    shifts_received: int = 0
    shifts_imported: int = 0
    shifts_updated: int = 0
    shifts_skipped_edited: int = 0


@dataclass
class CombinedDeviceSyncResult:
    """Combined summary for Sync My Device (Directory + Pre-Orders + Shifts)."""

    directory: DirectorySyncResult
    preorders: PreOrdersSyncResult
    shifts: ShiftsSyncResult = field(
        default_factory=lambda: ShiftsSyncResult(server_time=0, supported=False)
    )
