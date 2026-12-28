"""SQLite storage layer for TDA-Office (Milestone 1 + Milestone 2 schema foundation)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from tda_office.core.auth import hash_password, verify_password
from tda_office.core.config import default_backup_dir, default_db_path
from tda_office.core.models import (
    Address,
    Employee,
    PairedDevice,
    PreOrder,
    ProfileInfo,
    RideData,
    RideTemplate,
    Shift,
    ShiftEvent,
    UserAccount,
    new_uuid,
    now_ms,
)

SCHEMA_VERSION = 6

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_cache (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    company_name TEXT NOT NULL DEFAULT '',
    driver_name TEXT NOT NULL DEFAULT '',
    driver_id TEXT NOT NULL DEFAULT '',
    vehicle_number TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT 'EUR',
    pricing_plan_json TEXT NOT NULL DEFAULT '{}',
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS addresses (
    uuid TEXT PRIMARY KEY,
    first_name TEXT NOT NULL DEFAULT '',
    last_name TEXT NOT NULL DEFAULT '',
    postal_code TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    street TEXT NOT NULL DEFAULT '',
    house_number TEXT NOT NULL DEFAULT '',
    last_selected_date INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_addresses_updated_at ON addresses(updated_at);
CREATE INDEX IF NOT EXISTS idx_addresses_deleted_at ON addresses(deleted_at);

CREATE TABLE IF NOT EXISTS ride_templates (
    uuid TEXT PRIMARY KEY,
    template_name TEXT NOT NULL DEFAULT '',
    payer TEXT NOT NULL DEFAULT '',
    passenger TEXT NOT NULL DEFAULT '',
    start_address TEXT NOT NULL DEFAULT '',
    destination_address TEXT NOT NULL DEFAULT '',
    type_payment TEXT NOT NULL DEFAULT 'Cash',
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_ride_templates_updated_at ON ride_templates(updated_at);
CREATE INDEX IF NOT EXISTS idx_ride_templates_deleted_at ON ride_templates(deleted_at);

-- Multi-user / Admin / Employee / Allowed Devices tables (v2)
CREATE TABLE IF NOT EXISTS employees (
    uuid TEXT PRIMARY KEY,
    driver_id TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    last_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS users (
    uuid TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'DRIVER')),
    employee_uuid TEXT UNIQUE,
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (employee_uuid) REFERENCES employees(uuid) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS devices (
    uuid TEXT PRIMARY KEY,
    device_id TEXT NOT NULL UNIQUE,
    device_name TEXT NOT NULL DEFAULT '',
    last_host TEXT NOT NULL DEFAULT '',
    port INTEGER NOT NULL DEFAULT 8080,
    sync_token TEXT NOT NULL DEFAULT '',
    employee_uuid TEXT,
    is_allowed INTEGER NOT NULL DEFAULT 1,
    last_seen_at INTEGER NOT NULL DEFAULT 0,
    last_directory_sync_at INTEGER NOT NULL DEFAULT 0,
    last_local_directory_push_at INTEGER NOT NULL DEFAULT 0,
    last_preorders_sync_at INTEGER NOT NULL DEFAULT 0,
    last_local_preorders_push_at INTEGER NOT NULL DEFAULT 0,
    last_shifts_sync_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (employee_uuid) REFERENCES employees(uuid) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_devices_employee_uuid ON devices(employee_uuid);

-- Pre-Orders / Vorbestellungen (v3, sync-ready for future TD-Assist reminders)
CREATE TABLE IF NOT EXISTS pre_orders (
    uuid TEXT PRIMARY KEY,
    pickup_time INTEGER NOT NULL,
    passenger TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    payer TEXT NOT NULL DEFAULT '',
    start_address TEXT NOT NULL DEFAULT '',
    destination_address TEXT NOT NULL DEFAULT '',
    type_vehicle TEXT NOT NULL DEFAULT 'Taxi',
    type_payment TEXT NOT NULL DEFAULT 'Cash',
    is_bulky INTEGER NOT NULL DEFAULT 0,
    reminder_minutes INTEGER NOT NULL DEFAULT 15,
    status TEXT NOT NULL DEFAULT 'OPEN',
    employee_uuid TEXT,
    notes TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER,
    FOREIGN KEY (employee_uuid) REFERENCES employees(uuid) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_pre_orders_pickup_time ON pre_orders(pickup_time);
CREATE INDEX IF NOT EXISTS idx_pre_orders_employee_uuid ON pre_orders(employee_uuid);
CREATE INDEX IF NOT EXISTS idx_pre_orders_deleted_at ON pre_orders(deleted_at);

-- Milestone 2 foundation tables (matching SYNC-CONTRACT v1 + employee scoping)
CREATE TABLE IF NOT EXISTS shifts (
    uuid TEXT PRIMARY KEY,
    employee_uuid TEXT,
    device_id TEXT,
    start_time INTEGER NOT NULL,
    end_time INTEGER,
    company_name TEXT NOT NULL DEFAULT '',
    driver_name TEXT NOT NULL DEFAULT '',
    driver_id TEXT NOT NULL DEFAULT '',
    vehicle_number TEXT NOT NULL DEFAULT '',
    vehicle_counter_start REAL NOT NULL DEFAULT 0.0,
    vehicle_counter_end REAL NOT NULL DEFAULT 0.0,
    clock_counter_start REAL NOT NULL DEFAULT 0.0,
    clock_counter_end REAL NOT NULL DEFAULT 0.0,
    clock_counter_used_start REAL NOT NULL DEFAULT 0.0,
    clock_counter_used_end REAL NOT NULL DEFAULT 0.0,
    rides_counter_start INTEGER NOT NULL DEFAULT 0,
    rides_counter_end INTEGER NOT NULL DEFAULT 0,
    price_counter_start REAL NOT NULL DEFAULT 0.0,
    price_counter_end REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'IMPORTED',
    is_sent INTEGER NOT NULL DEFAULT 0,
    sent_at INTEGER,
    disqualified_at INTEGER,
    disqualified_reason TEXT NOT NULL DEFAULT '',
    raw_json TEXT,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_shifts_start_time ON shifts(start_time);

CREATE TABLE IF NOT EXISTS shift_events (
    uuid TEXT PRIMARY KEY,
    shift_uuid TEXT NOT NULL,
    type TEXT NOT NULL,
    start_time INTEGER NOT NULL,
    end_time INTEGER NOT NULL,
    distance_meters REAL NOT NULL DEFAULT 0.0,
    note TEXT NOT NULL DEFAULT '',
    ride_data_json TEXT,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted_at INTEGER,
    FOREIGN KEY (shift_uuid) REFERENCES shifts(uuid) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shift_events_shift_uuid ON shift_events(shift_uuid);
"""


class TdaDatabase:
    """Single-file SQLite database manager for TDA-Office."""

    def __init__(self, db_path: Path | None = None, backup_dir: Path | None = None) -> None:
        self.db_path = db_path or default_db_path()
        self.backup_dir = backup_dir or default_backup_dir()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            # Safe additive migration for existing v1 databases (shifts ownership columns)
            shift_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(shifts)").fetchall()
            }
            if "employee_uuid" not in shift_cols:
                conn.execute("ALTER TABLE shifts ADD COLUMN employee_uuid TEXT")
            if "device_id" not in shift_cols:
                conn.execute("ALTER TABLE shifts ADD COLUMN device_id TEXT")
            if "is_sent" not in shift_cols:
                conn.execute("ALTER TABLE shifts ADD COLUMN is_sent INTEGER NOT NULL DEFAULT 0")
            if "sent_at" not in shift_cols:
                conn.execute("ALTER TABLE shifts ADD COLUMN sent_at INTEGER")
            if "disqualified_at" not in shift_cols:
                conn.execute("ALTER TABLE shifts ADD COLUMN disqualified_at INTEGER")
            if "disqualified_reason" not in shift_cols:
                conn.execute(
                    "ALTER TABLE shifts ADD COLUMN disqualified_reason TEXT NOT NULL DEFAULT ''"
                )
            dev_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(devices)").fetchall()
            }
            if "last_preorders_sync_at" not in dev_cols:
                conn.execute(
                    "ALTER TABLE devices ADD COLUMN last_preorders_sync_at INTEGER NOT NULL DEFAULT 0"
                )
            if "last_local_preorders_push_at" not in dev_cols:
                conn.execute(
                    "ALTER TABLE devices ADD COLUMN last_local_preorders_push_at INTEGER NOT NULL DEFAULT 0"
                )
            if "last_shifts_sync_at" not in dev_cols:
                conn.execute(
                    "ALTER TABLE devices ADD COLUMN last_shifts_sync_at INTEGER NOT NULL DEFAULT 0"
                )
            conn.execute(
                """
                INSERT INTO sync_state(key, value) VALUES ('schema_version', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(SCHEMA_VERSION),),
            )

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------
    def create_backup(self, max_backups: int = 10) -> Path:
        """Create a consistent SQLite hot backup snapshot and prune old snapshots."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = self.backup_dir / f"tda_office_{stamp}.db"
        idx = 1
        while target.exists():
            target = self.backup_dir / f"tda_office_{stamp}_{idx}.db"
            idx += 1

        with self._connect() as src:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()

        backups = sorted(self.backup_dir.glob("tda_office_*.db"))
        if max_backups > 0 and len(backups) > max_backups:
            for old in backups[: len(backups) - max_backups]:
                old.unlink(missing_ok=True)
        return target

    # ------------------------------------------------------------------
    # Sync State
    # ------------------------------------------------------------------
    def get_sync_state(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM sync_state WHERE key = ?", (key,)
            ).fetchone()
            return str(row["value"]) if row else default

    def set_sync_state(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_state(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_last_directory_sync_at(self) -> int:
        raw = self.get_sync_state("last_directory_sync_at", "0")
        try:
            return int(raw)
        except ValueError:
            return 0

    def set_last_directory_sync_at(self, server_time: int) -> None:
        self.set_sync_state("last_directory_sync_at", str(int(server_time)))

    # ------------------------------------------------------------------
    # Profile Cache
    # ------------------------------------------------------------------
    def get_profile(self) -> ProfileInfo | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM profile_cache WHERE id = 1").fetchone()
            if not row:
                return None
            try:
                plan = json.loads(row["pricing_plan_json"] or "{}")
            except ValueError:
                plan = {}
            return ProfileInfo(
                company_name=row["company_name"],
                driver_name=row["driver_name"],
                driver_id=row["driver_id"],
                vehicle_number=row["vehicle_number"],
                currency=row["currency"],
                pricing_plan=plan if isinstance(plan, dict) else {},
                updated_at=int(row["updated_at"]),
            )

    def save_profile(self, profile: ProfileInfo) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO profile_cache(
                    id, company_name, driver_name, driver_id,
                    vehicle_number, currency, pricing_plan_json, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    company_name = excluded.company_name,
                    driver_name = excluded.driver_name,
                    driver_id = excluded.driver_id,
                    vehicle_number = excluded.vehicle_number,
                    currency = excluded.currency,
                    pricing_plan_json = excluded.pricing_plan_json,
                    updated_at = excluded.updated_at
                """,
                (
                    profile.company_name,
                    profile.driver_name,
                    profile.driver_id,
                    profile.vehicle_number,
                    profile.currency,
                    json.dumps(profile.pricing_plan, ensure_ascii=False),
                    int(profile.updated_at or now_ms()),
                ),
            )

    # ------------------------------------------------------------------
    # Addresses (Contacts)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_address(row: sqlite3.Row) -> Address:
        return Address(
            uuid=row["uuid"],
            first_name=row["first_name"],
            last_name=row["last_name"],
            postal_code=row["postal_code"],
            city=row["city"],
            street=row["street"],
            house_number=row["house_number"],
            last_selected_date=int(row["last_selected_date"]),
            updated_at=int(row["updated_at"]),
            deleted_at=int(row["deleted_at"]) if row["deleted_at"] is not None else None,
        )

    def list_addresses(self, include_deleted: bool = False, search: str = "") -> list[Address]:
        clauses: list[str] = []
        params: list[object] = []
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        q = search.strip()
        if q:
            like = f"%{q}%"
            clauses.append(
                "(first_name LIKE ? OR last_name LIKE ? OR postal_code LIKE ? "
                "OR city LIKE ? OR street LIKE ? OR house_number LIKE ?)"
            )
            params.extend([like] * 6)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM addresses {where} "
            "ORDER BY LOWER(last_name), LOWER(first_name), LOWER(street), house_number"
        )
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_address(r) for r in rows]

    def get_address(self, addr_uuid: str) -> Address | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM addresses WHERE uuid = ?", (addr_uuid,)
            ).fetchone()
        return self._row_to_address(row) if row else None

    def get_addresses_modified_since(self, since_ms: int) -> list[Address]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM addresses WHERE updated_at > ? ORDER BY updated_at ASC",
                (int(since_ms),),
            ).fetchall()
        return [self._row_to_address(r) for r in rows]

    def save_address(self, address: Address, touch_updated_at: bool = True) -> Address:
        if touch_updated_at:
            address.updated_at = now_ms()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO addresses(
                    uuid, first_name, last_name, postal_code, city,
                    street, house_number, last_selected_date, updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uuid) DO UPDATE SET
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    postal_code = excluded.postal_code,
                    city = excluded.city,
                    street = excluded.street,
                    house_number = excluded.house_number,
                    last_selected_date = excluded.last_selected_date,
                    updated_at = excluded.updated_at,
                    deleted_at = excluded.deleted_at
                """,
                (
                    address.uuid,
                    address.first_name.strip(),
                    address.last_name.strip(),
                    address.postal_code.strip(),
                    address.city.strip(),
                    address.street.strip(),
                    address.house_number.strip(),
                    int(address.last_selected_date),
                    int(address.updated_at),
                    int(address.deleted_at) if address.deleted_at is not None else None,
                ),
            )
        return address

    def soft_delete_address(self, addr_uuid: str) -> bool:
        ts = now_ms()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE addresses
                SET deleted_at = ?, updated_at = ?
                WHERE uuid = ? AND deleted_at IS NULL
                """,
                (ts, ts, addr_uuid),
            )
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Ride Templates
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_template(row: sqlite3.Row) -> RideTemplate:
        return RideTemplate(
            uuid=row["uuid"],
            template_name=row["template_name"],
            payer=row["payer"],
            passenger=row["passenger"],
            start_address=row["start_address"],
            destination_address=row["destination_address"],
            type_payment=row["type_payment"],
            updated_at=int(row["updated_at"]),
            deleted_at=int(row["deleted_at"]) if row["deleted_at"] is not None else None,
        )

    def list_ride_templates(
        self, include_deleted: bool = False, search: str = ""
    ) -> list[RideTemplate]:
        clauses: list[str] = []
        params: list[object] = []
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        q = search.strip()
        if q:
            like = f"%{q}%"
            clauses.append(
                "(template_name LIKE ? OR payer LIKE ? OR passenger LIKE ? "
                "OR start_address LIKE ? OR destination_address LIKE ? OR type_payment LIKE ?)"
            )
            params.extend([like] * 6)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM ride_templates {where} ORDER BY LOWER(template_name)"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_template(r) for r in rows]

    def get_ride_template(self, tpl_uuid: str) -> RideTemplate | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM ride_templates WHERE uuid = ?", (tpl_uuid,)
            ).fetchone()
        return self._row_to_template(row) if row else None

    def get_ride_templates_modified_since(self, since_ms: int) -> list[RideTemplate]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ride_templates WHERE updated_at > ? ORDER BY updated_at ASC",
                (int(since_ms),),
            ).fetchall()
        return [self._row_to_template(r) for r in rows]

    def save_ride_template(
        self, template: RideTemplate, touch_updated_at: bool = True
    ) -> RideTemplate:
        if touch_updated_at:
            template.updated_at = now_ms()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ride_templates(
                    uuid, template_name, payer, passenger,
                    start_address, destination_address, type_payment,
                    updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uuid) DO UPDATE SET
                    template_name = excluded.template_name,
                    payer = excluded.payer,
                    passenger = excluded.passenger,
                    start_address = excluded.start_address,
                    destination_address = excluded.destination_address,
                    type_payment = excluded.type_payment,
                    updated_at = excluded.updated_at,
                    deleted_at = excluded.deleted_at
                """,
                (
                    template.uuid,
                    template.template_name.strip(),
                    template.payer.strip(),
                    template.passenger.strip(),
                    template.start_address.strip(),
                    template.destination_address.strip(),
                    template.type_payment,
                    int(template.updated_at),
                    int(template.deleted_at) if template.deleted_at is not None else None,
                ),
            )
        return template

    def soft_delete_ride_template(self, tpl_uuid: str) -> bool:
        ts = now_ms()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE ride_templates
                SET deleted_at = ?, updated_at = ?
                WHERE uuid = ? AND deleted_at IS NULL
                """,
                (ts, ts, tpl_uuid),
            )
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Transactional Two-Way LWW Merge (SYNC-CONTRACT v1 §4.4)
    # ------------------------------------------------------------------
    def merge_directory_from_server(
        self,
        addresses: list[Address],
        templates: list[RideTemplate],
        server_time: int,
    ) -> tuple[int, int]:
        """Merge remote addresses & ride templates using Last-Write-Wins on updated_at.

        Returns (addresses_applied_count, templates_applied_count).
        """
        addr_applied = 0
        tpl_applied = 0
        with self._connect() as conn:
            for item in addresses:
                row = conn.execute(
                    "SELECT updated_at FROM addresses WHERE uuid = ?", (item.uuid,)
                ).fetchone()
                if row is None or item.updated_at >= int(row["updated_at"]):
                    conn.execute(
                        """
                        INSERT INTO addresses(
                            uuid, first_name, last_name, postal_code, city,
                            street, house_number, last_selected_date, updated_at, deleted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(uuid) DO UPDATE SET
                            first_name = excluded.first_name,
                            last_name = excluded.last_name,
                            postal_code = excluded.postal_code,
                            city = excluded.city,
                            street = excluded.street,
                            house_number = excluded.house_number,
                            last_selected_date = excluded.last_selected_date,
                            updated_at = excluded.updated_at,
                            deleted_at = excluded.deleted_at
                        """,
                        (
                            item.uuid,
                            item.first_name,
                            item.last_name,
                            item.postal_code,
                            item.city,
                            item.street,
                            item.house_number,
                            int(item.last_selected_date),
                            int(item.updated_at),
                            int(item.deleted_at) if item.deleted_at is not None else None,
                        ),
                    )
                    addr_applied += 1

            for tpl in templates:
                row = conn.execute(
                    "SELECT updated_at FROM ride_templates WHERE uuid = ?", (tpl.uuid,)
                ).fetchone()
                if row is None or tpl.updated_at >= int(row["updated_at"]):
                    conn.execute(
                        """
                        INSERT INTO ride_templates(
                            uuid, template_name, payer, passenger,
                            start_address, destination_address, type_payment,
                            updated_at, deleted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(uuid) DO UPDATE SET
                            template_name = excluded.template_name,
                            payer = excluded.payer,
                            passenger = excluded.passenger,
                            start_address = excluded.start_address,
                            destination_address = excluded.destination_address,
                            type_payment = excluded.type_payment,
                            updated_at = excluded.updated_at,
                            deleted_at = excluded.deleted_at
                        """,
                        (
                            tpl.uuid,
                            tpl.template_name,
                            tpl.payer,
                            tpl.passenger,
                            tpl.start_address,
                            tpl.destination_address,
                            tpl.type_payment,
                            int(tpl.updated_at),
                            int(tpl.deleted_at) if tpl.deleted_at is not None else None,
                        ),
                    )
                    tpl_applied += 1

            conn.execute(
                """
                INSERT INTO sync_state(key, value) VALUES ('last_directory_sync_at', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(int(server_time)),),
            )

        return addr_applied, tpl_applied

    def merge_directory_for_device(
        self,
        device_uuid: str,
        addresses: list[Address],
        templates: list[RideTemplate],
        server_time: int,
        local_push_time: int,
    ) -> tuple[int, int]:
        """Atomically merge remote directory records and advance per-device sync cursors."""
        addr_applied, tpl_applied = self.merge_directory_from_server(
            addresses, templates, server_time
        )
        ts = now_ms()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE devices
                SET last_directory_sync_at = ?,
                    last_local_directory_push_at = ?,
                    last_seen_at = ?,
                    updated_at = ?
                WHERE uuid = ?
                """,
                (int(server_time), int(local_push_time), ts, ts, device_uuid),
            )
        return addr_applied, tpl_applied

    # ------------------------------------------------------------------
    # Employees (Admin-managed driver contacts)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_employee(row: sqlite3.Row) -> Employee:
        return Employee(
            uuid=row["uuid"],
            driver_id=row["driver_id"],
            first_name=row["first_name"],
            last_name=row["last_name"],
            phone=row["phone"],
            email=row["email"],
            notes=row["notes"],
            active=bool(row["active"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )

    def list_employees(self, include_inactive: bool = True) -> list[Employee]:
        where = "" if include_inactive else "WHERE active = 1"
        sql = f"SELECT * FROM employees {where} ORDER BY LOWER(last_name), LOWER(first_name)"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_employee(r) for r in rows]

    def get_employee(self, emp_uuid: str) -> Employee | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM employees WHERE uuid = ?", (emp_uuid,)
            ).fetchone()
        return self._row_to_employee(row) if row else None

    def save_employee(self, emp: Employee) -> Employee:
        ts = now_ms()
        if not emp.created_at:
            emp.created_at = ts
        emp.updated_at = ts
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO employees(
                    uuid, driver_id, first_name, last_name, phone, email,
                    notes, active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uuid) DO UPDATE SET
                    driver_id = excluded.driver_id,
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    phone = excluded.phone,
                    email = excluded.email,
                    notes = excluded.notes,
                    active = excluded.active,
                    updated_at = excluded.updated_at
                """,
                (
                    emp.uuid,
                    emp.driver_id.strip(),
                    emp.first_name.strip(),
                    emp.last_name.strip(),
                    emp.phone.strip(),
                    emp.email.strip(),
                    emp.notes.strip(),
                    1 if emp.active else 0,
                    int(emp.created_at),
                    int(emp.updated_at),
                ),
            )
        return emp

    def delete_employee(self, emp_uuid: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM employees WHERE uuid = ?", (emp_uuid,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Users (Pure ADMIN superuser + DRIVER logins)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> UserAccount:
        return UserAccount(
            uuid=row["uuid"],
            username=row["username"],
            role=row["role"],
            employee_uuid=row["employee_uuid"],
            active=bool(row["active"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )

    def has_admin(self) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM users WHERE role = 'ADMIN' AND active = 1 LIMIT 1"
            ).fetchone()
        return row is not None

    def list_users(self, include_inactive: bool = True) -> list[UserAccount]:
        where = "" if include_inactive else "WHERE active = 1"
        sql = f"SELECT * FROM users {where} ORDER BY CASE WHEN role='ADMIN' THEN 0 ELSE 1 END, LOWER(username)"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_user(r) for r in rows]

    def get_user(self, user_uuid: str) -> UserAccount | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE uuid = ?", (user_uuid,)
            ).fetchone()
        return self._row_to_user(row) if row else None

    def get_user_by_username(self, username: str) -> UserAccount | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username.strip(),)
            ).fetchone()
        return self._row_to_user(row) if row else None

    def create_user(
        self,
        username: str,
        password: str,
        role: str = "DRIVER",
        employee_uuid: str | None = None,
    ) -> UserAccount:
        clean_user = username.strip()
        if not clean_user:
            raise ValueError("Username must not be empty.")
        if role not in ("ADMIN", "DRIVER"):
            raise ValueError(f"Unsupported role: {role!r}")
        if role == "ADMIN":
            employee_uuid = None  # Admin is pure superuser
        elif not employee_uuid:
            raise ValueError("A DRIVER user must be assigned to an Employee.")

        pw_hash = hash_password(password)
        ts = now_ms()
        account = UserAccount(
            uuid=new_uuid(),
            username=clean_user,
            role=role,
            employee_uuid=employee_uuid,
            active=True,
            created_at=ts,
            updated_at=ts,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users(
                    uuid, username, role, employee_uuid, password_hash,
                    active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    account.uuid,
                    account.username,
                    account.role,
                    account.employee_uuid,
                    pw_hash,
                    ts,
                    ts,
                ),
            )
        return account

    def authenticate_user(self, username: str, password: str) -> UserAccount | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE AND active = 1",
                (username.strip(),),
            ).fetchone()
        if not row:
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        return self._row_to_user(row)

    def update_user_password(self, user_uuid: str, new_password: str) -> bool:
        pw_hash = hash_password(new_password)
        ts = now_ms()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE uuid = ?",
                (pw_hash, ts, user_uuid),
            )
        return cur.rowcount > 0

    def set_user_active(self, user_uuid: str, active: bool) -> bool:
        ts = now_ms()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET active = ?, updated_at = ? WHERE uuid = ?",
                (1 if active else 0, ts, user_uuid),
            )
        return cur.rowcount > 0

    def delete_user(self, user_uuid: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM users WHERE uuid = ? AND role != 'ADMIN'", (user_uuid,)
            )
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Paired / Allowed TD-Assist Devices
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_device(row: sqlite3.Row) -> PairedDevice:
        return PairedDevice(
            uuid=row["uuid"],
            device_id=row["device_id"],
            device_name=row["device_name"],
            last_host=row["last_host"],
            port=int(row["port"]),
            sync_token=row["sync_token"],
            employee_uuid=row["employee_uuid"],
            is_allowed=bool(row["is_allowed"]),
            last_seen_at=int(row["last_seen_at"]),
            last_directory_sync_at=int(row["last_directory_sync_at"]),
            last_local_directory_push_at=int(row["last_local_directory_push_at"]),
            last_preorders_sync_at=int(row["last_preorders_sync_at"]),
            last_local_preorders_push_at=int(row["last_local_preorders_push_at"]),
            last_shifts_sync_at=int(row["last_shifts_sync_at"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )

    def list_devices(self) -> list[PairedDevice]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM devices ORDER BY LOWER(device_name), last_host"
            ).fetchall()
        return [self._row_to_device(r) for r in rows]

    def get_device(self, dev_uuid: str) -> PairedDevice | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM devices WHERE uuid = ?", (dev_uuid,)
            ).fetchone()
        return self._row_to_device(row) if row else None

    def get_device_by_device_id(self, device_id: str) -> PairedDevice | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM devices WHERE device_id = ?", (device_id.strip(),)
            ).fetchone()
        return self._row_to_device(row) if row else None

    def get_device_for_employee(self, employee_uuid: str) -> PairedDevice | None:
        """Return the active (allowed) device assigned to an employee, or any assigned device."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM devices
                WHERE employee_uuid = ?
                ORDER BY is_allowed DESC, updated_at DESC
                LIMIT 1
                """,
                (employee_uuid,),
            ).fetchone()
        return self._row_to_device(row) if row else None

    def save_device(self, device: PairedDevice) -> PairedDevice:
        ts = now_ms()
        if not device.created_at:
            device.created_at = ts
        device.updated_at = ts
        if not device.device_id.strip():
            device.device_id = f"legacy:{device.last_host.strip()}:{int(device.port)}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO devices(
                    uuid, device_id, device_name, last_host, port, sync_token,
                    employee_uuid, is_allowed, last_seen_at,
                    last_directory_sync_at, last_local_directory_push_at,
                    last_preorders_sync_at, last_local_preorders_push_at,
                    last_shifts_sync_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uuid) DO UPDATE SET
                    device_id = excluded.device_id,
                    device_name = excluded.device_name,
                    last_host = excluded.last_host,
                    port = excluded.port,
                    sync_token = excluded.sync_token,
                    employee_uuid = excluded.employee_uuid,
                    is_allowed = excluded.is_allowed,
                    last_seen_at = excluded.last_seen_at,
                    last_directory_sync_at = excluded.last_directory_sync_at,
                    last_local_directory_push_at = excluded.last_local_directory_push_at,
                    last_preorders_sync_at = excluded.last_preorders_sync_at,
                    last_local_preorders_push_at = excluded.last_local_preorders_push_at,
                    last_shifts_sync_at = excluded.last_shifts_sync_at,
                    updated_at = excluded.updated_at
                """,
                (
                    device.uuid,
                    device.device_id.strip(),
                    device.device_name.strip(),
                    device.last_host.strip(),
                    int(device.port),
                    device.sync_token.strip(),
                    device.employee_uuid,
                    1 if device.is_allowed else 0,
                    int(device.last_seen_at),
                    int(device.last_directory_sync_at),
                    int(device.last_local_directory_push_at),
                    int(device.last_preorders_sync_at),
                    int(device.last_local_preorders_push_at),
                    int(device.last_shifts_sync_at),
                    int(device.created_at),
                    int(device.updated_at),
                ),
            )
        return device

    def update_device_endpoint(
        self,
        dev_uuid: str,
        host: str,
        port: int,
        real_device_id: str = "",
        device_name: str = "",
    ) -> None:
        ts = now_ms()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT device_id, device_name FROM devices WHERE uuid = ?", (dev_uuid,)
            ).fetchone()
            if not row:
                return
            new_dev_id = row["device_id"]
            if real_device_id and str(row["device_id"]).startswith("legacy:"):
                # Upgrade legacy ID to real TD-Assist deviceId if no conflict exists
                conflict = conn.execute(
                    "SELECT 1 FROM devices WHERE device_id = ? AND uuid != ?",
                    (real_device_id, dev_uuid),
                ).fetchone()
                if not conflict:
                    new_dev_id = real_device_id
            new_name = row["device_name"] or device_name
            conn.execute(
                """
                UPDATE devices
                SET last_host = ?, port = ?, device_id = ?, device_name = ?,
                    last_seen_at = ?, updated_at = ?
                WHERE uuid = ?
                """,
                (host.strip(), int(port), new_dev_id, new_name, ts, ts, dev_uuid),
            )

    def delete_device(self, dev_uuid: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM devices WHERE uuid = ?", (dev_uuid,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Pre-Orders (Vorbestellungen)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_preorder(row: sqlite3.Row) -> PreOrder:
        return PreOrder(
            uuid=row["uuid"],
            pickup_time=int(row["pickup_time"]),
            passenger=row["passenger"],
            phone=row["phone"],
            payer=row["payer"],
            start_address=row["start_address"],
            destination_address=row["destination_address"],
            type_vehicle=row["type_vehicle"],
            type_payment=row["type_payment"],
            is_bulky=bool(row["is_bulky"]),
            reminder_minutes=int(row["reminder_minutes"]),
            status=row["status"],
            employee_uuid=row["employee_uuid"],
            notes=row["notes"],
            updated_at=int(row["updated_at"]),
            deleted_at=int(row["deleted_at"]) if row["deleted_at"] is not None else None,
        )

    def list_pre_orders(
        self,
        start_ms: int | None = None,
        end_ms: int | None = None,
        employee_uuid: str | None = None,
        include_unassigned: bool = True,
        status: str | None = None,
        include_deleted: bool = False,
        search: str = "",
    ) -> list[PreOrder]:
        """List pre-orders filtered by timespan, optional employee scope, status, and search."""
        clauses: list[str] = []
        params: list[object] = []

        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        if start_ms is not None:
            clauses.append("pickup_time >= ?")
            params.append(int(start_ms))
        if end_ms is not None:
            clauses.append("pickup_time <= ?")
            params.append(int(end_ms))
        if employee_uuid is not None:
            if include_unassigned:
                clauses.append("(employee_uuid = ? OR employee_uuid IS NULL)")
            else:
                clauses.append("employee_uuid = ?")
            params.append(employee_uuid)
        if status:
            clauses.append("status = ?")
            params.append(status)

        q = search.strip()
        if q:
            like = f"%{q}%"
            clauses.append(
                "(passenger LIKE ? OR phone LIKE ? OR payer LIKE ? "
                "OR start_address LIKE ? OR destination_address LIKE ? OR notes LIKE ?)"
            )
            params.extend([like] * 6)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM pre_orders {where} ORDER BY pickup_time ASC, LOWER(passenger)"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_preorder(r) for r in rows]

    def get_pre_order(self, order_uuid: str) -> PreOrder | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pre_orders WHERE uuid = ?", (order_uuid,)
            ).fetchone()
        return self._row_to_preorder(row) if row else None

    def save_pre_order(self, order: PreOrder, touch_updated_at: bool = True) -> PreOrder:
        if touch_updated_at:
            order.updated_at = now_ms()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pre_orders(
                    uuid, pickup_time, passenger, phone, payer,
                    start_address, destination_address, type_vehicle, type_payment,
                    is_bulky, reminder_minutes, status, employee_uuid, notes,
                    updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uuid) DO UPDATE SET
                    pickup_time = excluded.pickup_time,
                    passenger = excluded.passenger,
                    phone = excluded.phone,
                    payer = excluded.payer,
                    start_address = excluded.start_address,
                    destination_address = excluded.destination_address,
                    type_vehicle = excluded.type_vehicle,
                    type_payment = excluded.type_payment,
                    is_bulky = excluded.is_bulky,
                    reminder_minutes = excluded.reminder_minutes,
                    status = excluded.status,
                    employee_uuid = excluded.employee_uuid,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at,
                    deleted_at = excluded.deleted_at
                """,
                (
                    order.uuid,
                    int(order.pickup_time),
                    order.passenger.strip(),
                    order.phone.strip(),
                    order.payer.strip(),
                    order.start_address.strip(),
                    order.destination_address.strip(),
                    order.type_vehicle,
                    order.type_payment,
                    1 if order.is_bulky else 0,
                    int(order.reminder_minutes),
                    order.status,
                    order.employee_uuid,
                    order.notes.strip(),
                    int(order.updated_at),
                    int(order.deleted_at) if order.deleted_at is not None else None,
                ),
            )
        return order

    def soft_delete_pre_order(self, order_uuid: str) -> bool:
        ts = now_ms()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE pre_orders
                SET deleted_at = ?, updated_at = ?
                WHERE uuid = ? AND deleted_at IS NULL
                """,
                (ts, ts, order_uuid),
            )
        return cur.rowcount > 0

    def get_pre_orders_modified_since(
        self,
        since_ms: int,
        employee_uuid: str | None = None,
        include_unassigned: bool = True,
    ) -> list[PreOrder]:
        """Return pre-orders (including soft-deletes) modified after `since_ms` for sync."""
        clauses = ["updated_at > ?"]
        params: list[object] = [int(since_ms)]
        if employee_uuid is not None:
            if include_unassigned:
                clauses.append("(employee_uuid = ? OR employee_uuid IS NULL)")
            else:
                clauses.append("employee_uuid = ?")
            params.append(employee_uuid)
        sql = f"SELECT * FROM pre_orders WHERE {' AND '.join(clauses)} ORDER BY updated_at ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_preorder(r) for r in rows]

    def merge_pre_orders_for_device(
        self,
        device_uuid: str,
        orders: list[PreOrder],
        server_time: int,
        local_push_time: int,
    ) -> int:
        """Atomically LWW-merge remote pre-orders and advance per-device pre-order cursors.

        If an incoming pre-order references an `employee_uuid` created on another PC
        installation (not present in this local database's `employees` table), it is
        remapped to the syncing device's local `employee_uuid` (or NULL) so SQLite
        foreign-key integrity holds cleanly across multiple PCs.
        """
        applied = 0
        ts = now_ms()
        with self._connect() as conn:
            known_employees = {
                str(r["uuid"])
                for r in conn.execute("SELECT uuid FROM employees").fetchall()
            }
            dev_row = conn.execute(
                "SELECT employee_uuid FROM devices WHERE uuid = ?", (device_uuid,)
            ).fetchone()
            device_emp_uuid = (
                str(dev_row["employee_uuid"])
                if dev_row and dev_row["employee_uuid"]
                else None
            )
            if device_emp_uuid not in known_employees:
                device_emp_uuid = None

            for item in orders:
                row = conn.execute(
                    "SELECT updated_at FROM pre_orders WHERE uuid = ?", (item.uuid,)
                ).fetchone()
                if row is None or item.updated_at >= int(row["updated_at"]):
                    resolved_emp = item.employee_uuid
                    if resolved_emp and resolved_emp not in known_employees:
                        resolved_emp = device_emp_uuid

                    conn.execute(
                        """
                        INSERT INTO pre_orders(
                            uuid, pickup_time, passenger, phone, payer,
                            start_address, destination_address, type_vehicle, type_payment,
                            is_bulky, reminder_minutes, status, employee_uuid, notes,
                            updated_at, deleted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(uuid) DO UPDATE SET
                            pickup_time = excluded.pickup_time,
                            passenger = excluded.passenger,
                            phone = excluded.phone,
                            payer = excluded.payer,
                            start_address = excluded.start_address,
                            destination_address = excluded.destination_address,
                            type_vehicle = excluded.type_vehicle,
                            type_payment = excluded.type_payment,
                            is_bulky = excluded.is_bulky,
                            reminder_minutes = excluded.reminder_minutes,
                            status = excluded.status,
                            employee_uuid = excluded.employee_uuid,
                            notes = excluded.notes,
                            updated_at = excluded.updated_at,
                            deleted_at = excluded.deleted_at
                        """,
                        (
                            item.uuid,
                            int(item.pickup_time),
                            item.passenger,
                            item.phone,
                            item.payer,
                            item.start_address,
                            item.destination_address,
                            item.type_vehicle,
                            item.type_payment,
                            1 if item.is_bulky else 0,
                            int(item.reminder_minutes),
                            item.status,
                            resolved_emp,
                            item.notes,
                            int(item.updated_at),
                            int(item.deleted_at) if item.deleted_at is not None else None,
                        ),
                    )
                    applied += 1

            conn.execute(
                """
                UPDATE devices
                SET last_preorders_sync_at = ?,
                    last_local_preorders_push_at = ?,
                    last_seen_at = ?,
                    updated_at = ?
                WHERE uuid = ?
                """,
                (int(server_time), int(local_push_time), ts, ts, device_uuid),
            )
        return applied

    # ------------------------------------------------------------------
    # Shifts & Shift Events (Milestone 2A — One-Way Import + Archive)
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_shift_event(row: sqlite3.Row) -> ShiftEvent:
        rd: RideData | None = None
        raw_rd = row["ride_data_json"]
        if raw_rd:
            try:
                parsed = json.loads(raw_rd)
                if isinstance(parsed, dict):
                    rd = RideData.from_dto(parsed)
            except ValueError:
                rd = None
        return ShiftEvent(
            uuid=row["uuid"],
            shift_uuid=row["shift_uuid"],
            type=row["type"],
            start_time=int(row["start_time"]),
            end_time=int(row["end_time"]),
            distance_meters=float(row["distance_meters"]),
            note=row["note"],
            ride_data=rd,
            updated_at=int(row["updated_at"]),
            deleted_at=int(row["deleted_at"]) if row["deleted_at"] is not None else None,
        )

    @staticmethod
    def _row_to_shift(row: sqlite3.Row, events: list[ShiftEvent] | None = None) -> Shift:
        return Shift(
            uuid=row["uuid"],
            employee_uuid=row["employee_uuid"],
            device_id=row["device_id"],
            start_time=int(row["start_time"]),
            end_time=int(row["end_time"]) if row["end_time"] is not None else None,
            company_name=row["company_name"],
            driver_name=row["driver_name"],
            driver_id=row["driver_id"],
            vehicle_number=row["vehicle_number"],
            vehicle_counter_start=float(row["vehicle_counter_start"]),
            vehicle_counter_end=float(row["vehicle_counter_end"]),
            clock_counter_start=float(row["clock_counter_start"]),
            clock_counter_end=float(row["clock_counter_end"]),
            clock_counter_used_start=float(row["clock_counter_used_start"]),
            clock_counter_used_end=float(row["clock_counter_used_end"]),
            rides_counter_start=int(row["rides_counter_start"]),
            rides_counter_end=int(row["rides_counter_end"]),
            price_counter_start=float(row["price_counter_start"]),
            price_counter_end=float(row["price_counter_end"]),
            status=row["status"],
            is_sent=bool(row["is_sent"]),
            sent_at=int(row["sent_at"]) if row["sent_at"] is not None else None,
            disqualified_at=(
                int(row["disqualified_at"]) if row["disqualified_at"] is not None else None
            ),
            disqualified_reason=str(row["disqualified_reason"] or ""),
            raw_json=row["raw_json"],
            updated_at=int(row["updated_at"]),
            deleted_at=int(row["deleted_at"]) if row["deleted_at"] is not None else None,
            events=events if events is not None else [],
        )

    def get_shift_with_events(self, shift_uuid: str) -> Shift | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM shifts WHERE uuid = ?", (shift_uuid,)
            ).fetchone()
            if not row:
                return None
            ev_rows = conn.execute(
                """
                SELECT * FROM shift_events
                WHERE shift_uuid = ? AND deleted_at IS NULL
                ORDER BY start_time ASC, uuid ASC
                """,
                (shift_uuid,),
            ).fetchall()
        events = [self._row_to_shift_event(r) for r in ev_rows]
        return self._row_to_shift(row, events=events)

    def list_shifts(
        self,
        employee_uuid: str | None = None,
        status: str | None = None,
        year: int | None = None,
        month: int | None = None,
        include_disqualified: bool = False,
        include_deleted: bool = False,
        include_events: bool = True,
    ) -> list[Shift]:
        clauses: list[str] = []
        params: list[object] = []
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        if employee_uuid is not None:
            clauses.append("employee_uuid = ?")
            params.append(employee_uuid)
        if status:
            clauses.append("status = ?")
            params.append(status)
        elif not include_disqualified:
            clauses.append("status != 'DISQUALIFIED'")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM shifts {where} ORDER BY start_time DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            events_by_shift: dict[str, list[ShiftEvent]] = {}
            if include_events and rows:
                shift_ids = [str(r["uuid"]) for r in rows]
                placeholders = ",".join("?" for _ in shift_ids)
                ev_rows = conn.execute(
                    f"""
                    SELECT * FROM shift_events
                    WHERE shift_uuid IN ({placeholders}) AND deleted_at IS NULL
                    ORDER BY start_time ASC, uuid ASC
                    """,
                    shift_ids,
                ).fetchall()
                for er in ev_rows:
                    ev = self._row_to_shift_event(er)
                    events_by_shift.setdefault(ev.shift_uuid, []).append(ev)

        shifts = [
            self._row_to_shift(r, events=events_by_shift.get(str(r["uuid"]), []))
            for r in rows
        ]
        if year is not None and month is not None:
            filtered: list[Shift] = []
            for s in shifts:
                dt = datetime.fromtimestamp(s.start_time / 1000.0)
                if dt.year == year and dt.month == month:
                    filtered.append(s)
            return filtered
        return shifts

    def list_shift_months(
        self, employee_uuid: str | None = None, include_disqualified: bool = False
    ) -> list[tuple[int, int]]:
        """Return distinct (year, month) pairs descending for existing shifts."""
        clauses = ["deleted_at IS NULL"]
        params: list[object] = []
        if employee_uuid is not None:
            clauses.append("employee_uuid = ?")
            params.append(employee_uuid)
        if not include_disqualified:
            clauses.append("status != 'DISQUALIFIED'")
        sql = f"SELECT start_time FROM shifts WHERE {' AND '.join(clauses)}"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        months: set[tuple[int, int]] = set()
        for r in rows:
            dt = datetime.fromtimestamp(int(r["start_time"]) / 1000.0)
            months.add((dt.year, dt.month))
        return sorted(months, reverse=True)

    @staticmethod
    def _assert_shift_mutable(conn: sqlite3.Connection, shift_uuid: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT status, is_sent, raw_json FROM shifts WHERE uuid = ?", (shift_uuid,)
        ).fetchone()
        if row is None:
            raise ValueError(f"Shift not found: {shift_uuid}")
        if bool(row["is_sent"]):
            raise ValueError("Shift has already been sent to the company and cannot be modified.")
        return row

    def set_shift_status(self, shift_uuid: str, status: str) -> bool:
        if status not in ("IMPORTED", "REVIEWED", "FINALIZED"):
            raise ValueError(f"Unsupported shift status: {status!r}")
        ts = now_ms()
        with self._connect() as conn:
            self._assert_shift_mutable(conn, shift_uuid)
            cur = conn.execute(
                "UPDATE shifts SET status = ?, updated_at = ? WHERE uuid = ?",
                (status, ts, shift_uuid),
            )
        return cur.rowcount > 0

    def disqualify_shift(self, shift_uuid: str, reason: str) -> bool:
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValueError("A reason is required to disqualify a shift.")
        ts = now_ms()
        with self._connect() as conn:
            self._assert_shift_mutable(conn, shift_uuid)
            cur = conn.execute(
                """
                UPDATE shifts
                SET status = 'DISQUALIFIED',
                    disqualified_at = ?,
                    disqualified_reason = ?,
                    updated_at = ?
                WHERE uuid = ?
                """,
                (ts, clean_reason, ts, shift_uuid),
            )
        return cur.rowcount > 0

    def restore_disqualified_shift(self, shift_uuid: str) -> bool:
        ts = now_ms()
        with self._connect() as conn:
            self._assert_shift_mutable(conn, shift_uuid)
            cur = conn.execute(
                """
                UPDATE shifts
                SET status = 'REVIEWED',
                    disqualified_at = NULL,
                    disqualified_reason = '',
                    updated_at = ?
                WHERE uuid = ? AND status = 'DISQUALIFIED'
                """,
                (ts, shift_uuid),
            )
        return cur.rowcount > 0

    def mark_shift_sent(self, shift_uuid: str) -> bool:
        """Permanently lock a shift as sent to the company (`is_sent = 1`)."""
        ts = now_ms()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status, is_sent FROM shifts WHERE uuid = ?", (shift_uuid,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Shift not found: {shift_uuid}")
            if str(row["status"]) == "DISQUALIFIED":
                raise ValueError("A disqualified shift cannot be marked as sent.")
            if bool(row["is_sent"]):
                return False
            cur = conn.execute(
                """
                UPDATE shifts
                SET is_sent = 1,
                    sent_at = ?,
                    status = 'FINALIZED',
                    updated_at = ?
                WHERE uuid = ?
                """,
                (ts, ts, shift_uuid),
            )
        return cur.rowcount > 0

    def update_shift_details(self, shift: Shift) -> Shift:
        """Update shift metadata, start/end times, and counters (auto-marks REVIEWED)."""
        ts = now_ms()
        with self._connect() as conn:
            row = self._assert_shift_mutable(conn, shift.uuid)
            cur_status = str(row["status"])
            new_status = "REVIEWED" if cur_status == "IMPORTED" else cur_status
            conn.execute(
                """
                UPDATE shifts
                SET start_time = ?,
                    end_time = ?,
                    company_name = ?,
                    driver_name = ?,
                    driver_id = ?,
                    vehicle_number = ?,
                    vehicle_counter_start = ?,
                    vehicle_counter_end = ?,
                    clock_counter_start = ?,
                    clock_counter_end = ?,
                    clock_counter_used_start = ?,
                    clock_counter_used_end = ?,
                    rides_counter_start = ?,
                    rides_counter_end = ?,
                    price_counter_start = ?,
                    price_counter_end = ?,
                    status = ?,
                    updated_at = ?
                WHERE uuid = ?
                """,
                (
                    int(shift.start_time),
                    int(shift.end_time) if shift.end_time is not None else None,
                    shift.company_name.strip(),
                    shift.driver_name.strip(),
                    shift.driver_id.strip(),
                    shift.vehicle_number.strip(),
                    float(shift.vehicle_counter_start),
                    float(shift.vehicle_counter_end),
                    float(shift.clock_counter_start),
                    float(shift.clock_counter_end),
                    float(shift.clock_counter_used_start),
                    float(shift.clock_counter_used_end),
                    int(shift.rides_counter_start),
                    int(shift.rides_counter_end),
                    float(shift.price_counter_start),
                    float(shift.price_counter_end),
                    new_status,
                    ts,
                    shift.uuid,
                ),
            )
        shift.status = new_status
        shift.updated_at = ts
        return shift

    def save_shift_event(self, shift_uuid: str, event: ShiftEvent) -> ShiftEvent:
        """Insert or update a ShiftEvent on a mutable shift (auto-marks shift REVIEWED)."""
        ts = now_ms()
        event.shift_uuid = shift_uuid
        event.updated_at = ts
        rd_json = (
            json.dumps(event.ride_data.to_dto(), ensure_ascii=False)
            if event.type == "TAXI" and event.ride_data is not None
            else None
        )
        with self._connect() as conn:
            row = self._assert_shift_mutable(conn, shift_uuid)
            cur_status = str(row["status"])
            new_status = "REVIEWED" if cur_status == "IMPORTED" else cur_status
            conn.execute(
                """
                INSERT INTO shift_events(
                    uuid, shift_uuid, type, start_time, end_time,
                    distance_meters, note, ride_data_json, updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(uuid) DO UPDATE SET
                    type = excluded.type,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    distance_meters = excluded.distance_meters,
                    note = excluded.note,
                    ride_data_json = excluded.ride_data_json,
                    updated_at = excluded.updated_at,
                    deleted_at = NULL
                """,
                (
                    event.uuid,
                    shift_uuid,
                    event.type,
                    int(event.start_time),
                    int(event.end_time),
                    float(event.distance_meters),
                    event.note.strip(),
                    rd_json,
                    ts,
                ),
            )
            conn.execute(
                "UPDATE shifts SET status = ?, updated_at = ? WHERE uuid = ?",
                (new_status, ts, shift_uuid),
            )
        return event

    def soft_delete_shift_event(self, shift_uuid: str, event_uuid: str) -> bool:
        """Soft-delete a ShiftEvent on a mutable shift (auto-marks shift REVIEWED)."""
        ts = now_ms()
        with self._connect() as conn:
            row = self._assert_shift_mutable(conn, shift_uuid)
            cur_status = str(row["status"])
            new_status = "REVIEWED" if cur_status == "IMPORTED" else cur_status
            cur = conn.execute(
                """
                UPDATE shift_events
                SET deleted_at = ?, updated_at = ?
                WHERE uuid = ? AND shift_uuid = ? AND deleted_at IS NULL
                """,
                (ts, ts, event_uuid, shift_uuid),
            )
            if cur.rowcount > 0:
                conn.execute(
                    "UPDATE shifts SET status = ?, updated_at = ? WHERE uuid = ?",
                    (new_status, ts, shift_uuid),
                )
        return cur.rowcount > 0

    def reset_shift_from_raw(self, shift_uuid: str) -> bool:
        """Restore a mutable shift and its events back to the original raw phone snapshot."""
        with self._connect() as conn:
            row = self._assert_shift_mutable(conn, shift_uuid)
            raw_txt = row["raw_json"]
            if not raw_txt:
                return False
            parsed = json.loads(raw_txt)
            raw_shift = Shift.from_dto(parsed)
            ts = now_ms()
            conn.execute(
                """
                UPDATE shifts
                SET start_time = ?,
                    end_time = ?,
                    company_name = ?,
                    driver_name = ?,
                    driver_id = ?,
                    vehicle_number = ?,
                    vehicle_counter_start = ?,
                    vehicle_counter_end = ?,
                    clock_counter_start = ?,
                    clock_counter_end = ?,
                    clock_counter_used_start = ?,
                    clock_counter_used_end = ?,
                    rides_counter_start = ?,
                    rides_counter_end = ?,
                    price_counter_start = ?,
                    price_counter_end = ?,
                    status = 'IMPORTED',
                    disqualified_at = NULL,
                    disqualified_reason = '',
                    updated_at = ?
                WHERE uuid = ?
                """,
                (
                    int(raw_shift.start_time),
                    int(raw_shift.end_time) if raw_shift.end_time is not None else None,
                    raw_shift.company_name,
                    raw_shift.driver_name,
                    raw_shift.driver_id,
                    raw_shift.vehicle_number,
                    float(raw_shift.vehicle_counter_start),
                    float(raw_shift.vehicle_counter_end),
                    float(raw_shift.clock_counter_start),
                    float(raw_shift.clock_counter_end),
                    float(raw_shift.clock_counter_used_start),
                    float(raw_shift.clock_counter_used_end),
                    int(raw_shift.rides_counter_start),
                    int(raw_shift.rides_counter_end),
                    float(raw_shift.price_counter_start),
                    float(raw_shift.price_counter_end),
                    ts,
                    shift_uuid,
                ),
            )
            conn.execute("DELETE FROM shift_events WHERE shift_uuid = ?", (shift_uuid,))
            for ev in raw_shift.events:
                rd_json = (
                    json.dumps(ev.ride_data.to_dto(), ensure_ascii=False)
                    if ev.ride_data is not None
                    else None
                )
                conn.execute(
                    """
                    INSERT INTO shift_events(
                        uuid, shift_uuid, type, start_time, end_time,
                        distance_meters, note, ride_data_json, updated_at, deleted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev.uuid,
                        shift_uuid,
                        ev.type,
                        int(ev.start_time),
                        int(ev.end_time),
                        float(ev.distance_meters),
                        ev.note,
                        rd_json,
                        int(ev.updated_at),
                        int(ev.deleted_at) if ev.deleted_at is not None else None,
                    ),
                )
        return True

    @staticmethod
    def _midpoint_counter(start: float, end: float, decimals: int = 1) -> float:
        if start == 0.0 and end == 0.0:
            return 0.0
        mid = (start + end) / 2.0
        if decimals == 0 or (
            decimals == 1
            and abs(start - round(start)) < 1e-6
            and abs(end - round(end)) < 1e-6
        ):
            return float(round(mid))
        return round(mid, decimals)

    def split_shift(
        self,
        shift_uuid: str,
        split_event_uuid: str,
        shift1_end_time: int,
        shift2_start_time: int,
    ) -> tuple[Shift, Shift]:
        """Split one mutable shift into two logical shifts at `split_event_uuid`.

        - Shift 1 keeps the original `shift_uuid` (status='REVIEWED', preventing phone re-sync
          from re-importing the unsplit shift), keeps start counters, gets midpoint end counters,
          and keeps all active events before `split_event_uuid`.
        - Shift 2 is created with a new UUID (status='REVIEWED'), gets midpoint start counters,
          keeps original end counters, and receives `split_event_uuid` and all later active events
          (with fresh event UUIDs).
        """
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM shifts WHERE uuid = ?", (shift_uuid,)).fetchone()
            if row is None:
                raise ValueError(f"Shift not found: {shift_uuid}")
            if bool(row["is_sent"]):
                raise ValueError("Shift has already been sent to the company and cannot be modified.")
            if row["status"] == "DISQUALIFIED":
                raise ValueError("Restore a disqualified shift before splitting it.")

            ev_rows = conn.execute(
                """
                SELECT * FROM shift_events
                WHERE shift_uuid = ? AND deleted_at IS NULL
                ORDER BY start_time ASC, uuid ASC
                """,
                (shift_uuid,),
            ).fetchall()
            if len(ev_rows) < 2:
                raise ValueError("A shift needs at least 2 events to be split.")

            split_idx = next(
                (i for i, r in enumerate(ev_rows) if r["uuid"] == split_event_uuid), -1
            )
            if split_idx <= 0:
                raise ValueError("Split point must leave at least 1 event in both shifts.")

            mid_veh = self._midpoint_counter(
                float(row["vehicle_counter_start"]), float(row["vehicle_counter_end"]), 1
            )
            mid_clk = self._midpoint_counter(
                float(row["clock_counter_start"]), float(row["clock_counter_end"]), 1
            )
            mid_used = self._midpoint_counter(
                float(row["clock_counter_used_start"]), float(row["clock_counter_used_end"]), 1
            )
            r_start = int(row["rides_counter_start"])
            r_end = int(row["rides_counter_end"])
            mid_rides = 0 if (r_start == 0 and r_end == 0) else (r_start + r_end) // 2
            mid_price = self._midpoint_counter(
                float(row["price_counter_start"]), float(row["price_counter_end"]), 2
            )

            ts = now_ms()
            shift2_uuid = new_uuid()

            # 1. Update Shift 1 (original UUID)
            conn.execute(
                """
                UPDATE shifts
                SET end_time = ?,
                    vehicle_counter_end = ?,
                    clock_counter_end = ?,
                    clock_counter_used_end = ?,
                    rides_counter_end = ?,
                    price_counter_end = ?,
                    status = 'REVIEWED',
                    updated_at = ?
                WHERE uuid = ?
                """,
                (
                    int(shift1_end_time),
                    mid_veh,
                    mid_clk,
                    mid_used,
                    mid_rides,
                    mid_price,
                    ts,
                    shift_uuid,
                ),
            )

            # 2. Insert Shift 2 (new UUID)
            conn.execute(
                """
                INSERT INTO shifts(
                    uuid, employee_uuid, device_id, start_time, end_time,
                    company_name, driver_name, driver_id, vehicle_number,
                    vehicle_counter_start, vehicle_counter_end,
                    clock_counter_start, clock_counter_end,
                    clock_counter_used_start, clock_counter_used_end,
                    rides_counter_start, rides_counter_end,
                    price_counter_start, price_counter_end,
                    status, is_sent, sent_at, disqualified_at, disqualified_reason,
                    raw_json, updated_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'REVIEWED', 0, NULL, NULL, '', NULL, ?, NULL)
                """,
                (
                    shift2_uuid,
                    row["employee_uuid"],
                    row["device_id"],
                    int(shift2_start_time),
                    int(row["end_time"]) if row["end_time"] is not None else None,
                    row["company_name"],
                    row["driver_name"],
                    row["driver_id"],
                    row["vehicle_number"],
                    mid_veh,
                    float(row["vehicle_counter_end"]),
                    mid_clk,
                    float(row["clock_counter_end"]),
                    mid_used,
                    float(row["clock_counter_used_end"]),
                    mid_rides,
                    r_end,
                    mid_price,
                    float(row["price_counter_end"]),
                    ts,
                ),
            )

            # 3. Move events [split_idx:] to Shift 2 (with fresh UUIDs)
            moved_rows = ev_rows[split_idx:]
            for ev_row in moved_rows:
                conn.execute("DELETE FROM shift_events WHERE uuid = ?", (ev_row["uuid"],))
                conn.execute(
                    """
                    INSERT INTO shift_events(
                        uuid, shift_uuid, type, start_time, end_time,
                        distance_meters, note, ride_data_json, updated_at, deleted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        new_uuid(),
                        shift2_uuid,
                        ev_row["type"],
                        int(ev_row["start_time"]),
                        int(ev_row["end_time"]),
                        float(ev_row["distance_meters"]),
                        ev_row["note"],
                        ev_row["ride_data_json"],
                        ts,
                    ),
                )

        s1 = self.get_shift_with_events(shift_uuid)
        s2 = self.get_shift_with_events(shift2_uuid)
        assert s1 is not None and s2 is not None
        return s1, s2

    def import_shifts_for_device(
        self,
        device_uuid: str,
        employee_uuid: str | None,
        device_id: str,
        shifts: list[Shift],
        server_time: int,
    ) -> tuple[int, int, int]:
        """One-way import of Shifts + Events from TD-Assist (SYNC-CONTRACT v1 §4.3).

        Protects any locally REVIEWED, FINALIZED, DISQUALIFIED, or sent shift from overwrite.
        Returns (imported_new, updated_existing, skipped_edited).
        """
        imported = 0
        updated = 0
        skipped = 0
        ts = now_ms()

        with self._connect() as conn:
            for sh in shifts:
                existing = conn.execute(
                    "SELECT status, is_sent, updated_at FROM shifts WHERE uuid = ?", (sh.uuid,)
                ).fetchone()
                raw_snapshot = json.dumps(sh.to_dto(), ensure_ascii=False)

                if existing is not None:
                    cur_status = str(existing["status"])
                    if bool(existing["is_sent"]) or cur_status in (
                        "REVIEWED",
                        "FINALIZED",
                        "DISQUALIFIED",
                    ):
                        skipped += 1
                        continue
                    if sh.updated_at < int(existing["updated_at"]):
                        continue
                    updated += 1
                else:
                    imported += 1

                conn.execute(
                    """
                    INSERT INTO shifts(
                        uuid, employee_uuid, device_id, start_time, end_time,
                        company_name, driver_name, driver_id, vehicle_number,
                        vehicle_counter_start, vehicle_counter_end,
                        clock_counter_start, clock_counter_end,
                        clock_counter_used_start, clock_counter_used_end,
                        rides_counter_start, rides_counter_end,
                        price_counter_start, price_counter_end,
                        status, raw_json, updated_at, deleted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'IMPORTED', ?, ?, ?)
                    ON CONFLICT(uuid) DO UPDATE SET
                        employee_uuid = COALESCE(shifts.employee_uuid, excluded.employee_uuid),
                        device_id = COALESCE(shifts.device_id, excluded.device_id),
                        start_time = excluded.start_time,
                        end_time = excluded.end_time,
                        company_name = excluded.company_name,
                        driver_name = excluded.driver_name,
                        driver_id = excluded.driver_id,
                        vehicle_number = excluded.vehicle_number,
                        vehicle_counter_start = excluded.vehicle_counter_start,
                        vehicle_counter_end = excluded.vehicle_counter_end,
                        clock_counter_start = excluded.clock_counter_start,
                        clock_counter_end = excluded.clock_counter_end,
                        clock_counter_used_start = excluded.clock_counter_used_start,
                        clock_counter_used_end = excluded.clock_counter_used_end,
                        rides_counter_start = excluded.rides_counter_start,
                        rides_counter_end = excluded.rides_counter_end,
                        price_counter_start = excluded.price_counter_start,
                        price_counter_end = excluded.price_counter_end,
                        raw_json = excluded.raw_json,
                        updated_at = excluded.updated_at,
                        deleted_at = excluded.deleted_at
                    """,
                    (
                        sh.uuid,
                        employee_uuid,
                        device_id,
                        int(sh.start_time),
                        int(sh.end_time) if sh.end_time is not None else None,
                        sh.company_name,
                        sh.driver_name,
                        sh.driver_id,
                        sh.vehicle_number,
                        float(sh.vehicle_counter_start),
                        float(sh.vehicle_counter_end),
                        float(sh.clock_counter_start),
                        float(sh.clock_counter_end),
                        float(sh.clock_counter_used_start),
                        float(sh.clock_counter_used_end),
                        int(sh.rides_counter_start),
                        int(sh.rides_counter_end),
                        float(sh.price_counter_start),
                        float(sh.price_counter_end),
                        raw_snapshot,
                        int(sh.updated_at),
                        int(sh.deleted_at) if sh.deleted_at is not None else None,
                    ),
                )

                conn.execute("DELETE FROM shift_events WHERE shift_uuid = ?", (sh.uuid,))
                for ev in sh.events:
                    rd_json = (
                        json.dumps(ev.ride_data.to_dto(), ensure_ascii=False)
                        if ev.ride_data is not None
                        else None
                    )
                    conn.execute(
                        """
                        INSERT INTO shift_events(
                            uuid, shift_uuid, type, start_time, end_time,
                            distance_meters, note, ride_data_json, updated_at, deleted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ev.uuid,
                            sh.uuid,
                            ev.type,
                            int(ev.start_time),
                            int(ev.end_time),
                            float(ev.distance_meters),
                            ev.note,
                            rd_json,
                            int(ev.updated_at),
                            int(ev.deleted_at) if ev.deleted_at is not None else None,
                        ),
                    )

            conn.execute(
                """
                UPDATE devices
                SET last_shifts_sync_at = ?, last_seen_at = ?, updated_at = ?
                WHERE uuid = ?
                """,
                (int(server_time), ts, ts, device_uuid),
            )

        return imported, updated, skipped
