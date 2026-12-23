"""Pure-stdlib HTTP+JSON LAN sync client implementing SYNC-CONTRACT v1."""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any

from tda_office import __api_version__, __version__
from tda_office.core.config import AppConfig
from tda_office.core.database import TdaDatabase
from tda_office.core.models import (
    Address,
    CombinedDeviceSyncResult,
    DirectorySyncResult,
    DiscoveredDevice,
    PairedDevice,
    PairResult,
    PingInfo,
    PreOrder,
    PreOrdersSyncResult,
    ProfileInfo,
    RideTemplate,
    Shift,
    ShiftsSyncResult,
    SyncError,
    now_ms,
)

DISCOVERY_UDP_PORT = 8081
DISCOVERY_PROBE = b"TDA-DISCOVER-V1"


def _detect_primary_lan_ipv4() -> str | None:
    """Detect the PC's primary LAN IPv4 address without sending any packets."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        return None
    finally:
        sock.close()
    return None


def _probe_tcp_td_assist(host: str, http_port: int, connect_timeout: float = 0.25) -> DiscoveredDevice | None:
    """Check if `host:http_port` serves TD-Assist's GET /api/v1/ping."""
    try:
        conn = socket.create_connection((host, http_port), timeout=connect_timeout)
        conn.close()
    except OSError:
        return None

    url = f"http://{host}:{http_port}/api/v1/ping"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": f"tda-office/{__version__}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None

    if not isinstance(data, dict) or data.get("service") != "td-assist":
        return None
    dev_name = str(data.get("deviceName") or "").strip() or f"TD-Assist ({host})"
    return DiscoveredDevice(
        host=host,
        http_port=http_port,
        device_id=str(data.get("deviceId") or "").strip(),
        device_name=dev_name,
        api_version=int(data.get("apiVersion") or 1),
        pairing_open=bool(data.get("pairingOpen", False)),
    )


def scan_lan_tcp_td_assist(
    http_port: int = 8080,
    local_ip: str | None = None,
    connect_timeout: float = 0.25,
) -> list[DiscoveredDevice]:
    """Scan the PC's local /24 subnet for TD-Assist over outbound TCP (ufw/firewall friendly)."""
    my_ip = local_ip or _detect_primary_lan_ipv4()
    if not my_ip:
        return []
    try:
        net = ipaddress.IPv4Network(f"{my_ip}/24", strict=False)
    except ValueError:
        return []

    candidates = [str(h) for h in net.hosts() if str(h) != my_ip]
    found: list[DiscoveredDevice] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        futures = [
            pool.submit(_probe_tcp_td_assist, ip, http_port, connect_timeout)
            for ip in candidates
        ]
        for fut in concurrent.futures.as_completed(futures):
            dev = fut.result()
            if dev is not None:
                found.append(dev)
    return sorted(found, key=lambda d: (not d.pairing_open, d.host))


def discover_td_assist(
    timeout_seconds: float = 2.0,
    udp_port: int = DISCOVERY_UDP_PORT,
    broadcast_addr: str = "255.255.255.255",
    http_port: int = 8080,
    enable_tcp_fallback: bool = True,
) -> list[DiscoveredDevice]:
    """Find TD-Assist phones on the local LAN via UDP broadcast + outbound TCP /24 fallback."""
    found: dict[tuple[str, int], DiscoveredDevice] = {}
    udp_timeout = min(timeout_seconds, 0.7) if enable_tcp_fallback else timeout_seconds
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        targets = [broadcast_addr]
        if broadcast_addr == "255.255.255.255":
            my_ip = _detect_primary_lan_ipv4()
            if my_ip:
                try:
                    subnet_brd = str(ipaddress.IPv4Network(f"{my_ip}/24", strict=False).broadcast_address)
                    if subnet_brd not in targets:
                        targets.append(subnet_brd)
                except ValueError:
                    pass
        sent_any = False
        for target in targets:
            try:
                sock.sendto(DISCOVERY_PROBE, (target, udp_port))
                sent_any = True
            except OSError:
                continue

        if sent_any:
            deadline = time.monotonic() + max(0.2, udp_timeout)
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                sock.settimeout(max(0.05, min(0.25, remaining)))
                try:
                    raw, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break

                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    continue
                if not isinstance(data, dict) or data.get("service") != "td-assist":
                    continue

                host = str(addr[0])
                dev_port = int(data.get("httpPort") or http_port)
                dev = DiscoveredDevice(
                    host=host,
                    http_port=dev_port,
                    device_id=str(data.get("deviceId") or "").strip(),
                    device_name=str(data.get("deviceName") or "TD-Assist"),
                    api_version=int(data.get("apiVersion") or 1),
                    pairing_open=bool(data.get("pairingOpen", False)),
                )
                found[(host, dev_port)] = dev
                if dev.pairing_open:
                    break
    finally:
        sock.close()

    if found:
        return sorted(found.values(), key=lambda d: (not d.pairing_open, d.host))

    if enable_tcp_fallback:
        return scan_lan_tcp_td_assist(http_port=http_port)

    return []


class TdaSyncClient:
    """Client talking to TD-Assist's embedded Ktor LAN server (`/api/v1/*`)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    @classmethod
    def from_device(
        cls,
        device: PairedDevice,
        timeout_seconds: int = 10,
        backup_before_sync: bool = True,
        max_backups: int = 10,
    ) -> TdaSyncClient:
        return cls(
            AppConfig(
                host=device.last_host,
                port=device.port,
                sync_token=device.sync_token,
                timeout_seconds=timeout_seconds,
                backup_before_sync=backup_before_sync,
                max_backups=max_backups,
            )
        )

    def _require_base_url(self) -> str:
        url = self.config.base_url
        if not url:
            raise SyncError("TD-Assist host IP is not configured. Open Connection Settings first.")
        return url

    def _require_token(self) -> str:
        token = self.config.sync_token.strip()
        if not token:
            raise SyncError("Pairing token is not configured. Open Connection Settings first.")
        return token

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        base_url = self._require_base_url()
        url = f"{base_url}{path}"
        headers = {
            "Accept": "application/json",
            "User-Agent": f"tda-office/{__version__}",
        }
        if authenticated:
            headers["Authorization"] = f"Bearer {self._require_token()}"

        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_seconds) as resp:
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            err_body = ""
            err_code = ""
            try:
                parsed = json.loads(exc.read().decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    err_code = str(parsed.get("error") or "")
                    err_body = str(parsed.get("message") or "")
            except Exception:
                pass
            finally:
                exc.close()
            if exc.code == 401:
                msg = err_body or "Authentication failed (401). Check your pairing token."
            elif exc.code == 403 and err_code == "PAIRING_CLOSED":
                msg = err_body or (
                    "Pairing mode is not active on TD-Assist. "
                    "Tap 'Pair Office PC' on your phone first."
                )
            else:
                msg = err_body or f"TD-Assist returned HTTP {exc.code}."
            raise SyncError(msg, status_code=exc.code, error_code=err_code) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise SyncError(
                f"Cannot reach TD-Assist at {base_url} ({reason}). "
                "Make sure both devices are on the same Wi-Fi and Office Sync is running."
            ) from exc
        except TimeoutError as exc:
            raise SyncError(
                f"Connection to TD-Assist at {base_url} timed out after "
                f"{self.config.timeout_seconds}s."
            ) from exc
        except OSError as exc:
            raise SyncError(f"Network error contacting TD-Assist: {exc}") from exc

        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except ValueError as exc:
            raise SyncError(f"Invalid JSON received from {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise SyncError(f"Unexpected JSON payload type from {path} (expected object).")
        return data

    # ------------------------------------------------------------------
    # Endpoints (SYNC-CONTRACT v1 §4)
    # ------------------------------------------------------------------
    def ping(self) -> PingInfo:
        """GET /api/v1/ping (unauthenticated reachability & API compatibility check)."""
        data = self._request_json("GET", "/api/v1/ping", authenticated=False)
        service = str(data.get("service") or "")
        api_version = int(data.get("apiVersion") or 0)
        if service != "td-assist":
            raise SyncError(
                f"Endpoint responded, but is not TD-Assist (service={service!r})."
            )
        if api_version != __api_version__:
            raise SyncError(
                f"Incompatible TD-Assist API version: got v{api_version}, "
                f"expected v{__api_version__}."
            )
        return PingInfo(
            service=service,
            api_version=api_version,
            app_version=str(data.get("appVersion") or ""),
            server_time=int(data.get("serverTime") or 0),
            pairing_open=bool(data.get("pairingOpen", False)),
            device_id=str(data.get("deviceId") or "").strip(),
            device_name=str(data.get("deviceName") or "").strip(),
        )

    def pair(self, client_name: str = "") -> PairResult:
        """POST /api/v1/pair during TD-Assist's 60-second pairing window."""
        name = client_name.strip() or socket.gethostname() or "tda-office"
        data = self._request_json(
            "POST",
            "/api/v1/pair",
            payload={"clientName": name},
            authenticated=False,
        )
        token = str(data.get("syncToken") or "").strip()
        if not token:
            raise SyncError("TD-Assist pairing response did not include a syncToken.")
        return PairResult(
            host=self.config.host.strip(),
            port=int(self.config.port),
            sync_token=token,
            device_id=str(data.get("deviceId") or "").strip(),
            device_name=str(data.get("deviceName") or "").strip(),
            app_version=str(data.get("appVersion") or ""),
            driver_name=str(data.get("driverName") or ""),
            company_name=str(data.get("companyName") or ""),
        )

    def fetch_profile(self) -> ProfileInfo:
        """GET /api/v1/profile (authenticated profile & pricing plan)."""
        data = self._request_json("GET", "/api/v1/profile", authenticated=True)
        return ProfileInfo.from_dto(data)

    def test_connection(self) -> tuple[PingInfo, ProfileInfo]:
        """Verify reachability, API compatibility, and pairing token."""
        ping_info = self.ping()
        profile = self.fetch_profile()
        return ping_info, profile

    def sync_directory(self, db: TdaDatabase) -> DirectorySyncResult:
        """Perform a two-way LWW sync of Addresses and Ride Templates.

        Uses two independent sync cursors to stay immune to phone/PC clock skew:
        - `last_directory_sync_at` (server clock): tells TD-Assist what to return.
        - `last_local_directory_push_at` (PC clock): selects local edits to push.
        """
        # 1. Verify reachability & fetch latest profile
        self.ping()
        profile = self.fetch_profile()
        db.save_profile(profile)

        # 2. Gather local changes since last successful push (PC clock)
        last_server_sync_at = db.get_last_directory_sync_at()
        raw_local_push = db.get_sync_state("last_local_directory_push_at", "0")
        try:
            last_local_push_at = int(raw_local_push)
        except ValueError:
            last_local_push_at = 0

        push_capture_time = now_ms()
        outgoing_addresses = db.get_addresses_modified_since(last_local_push_at)
        outgoing_templates = db.get_ride_templates_modified_since(last_local_push_at)

        # 3. Call POST /api/v1/sync/directory
        request_body = {
            "lastSyncAt": last_server_sync_at,
            "addresses": [a.to_dto() for a in outgoing_addresses],
            "rideTemplates": [t.to_dto() for t in outgoing_templates],
        }
        response = self._request_json(
            "POST",
            "/api/v1/sync/directory",
            payload=request_body,
            authenticated=True,
        )

        server_time = int(response.get("serverTime") or now_ms())
        raw_addresses = response.get("addresses") or []
        raw_templates = response.get("rideTemplates") or []
        if not isinstance(raw_addresses, list) or not isinstance(raw_templates, list):
            raise SyncError("Invalid directory sync response: expected lists.")

        try:
            incoming_addresses = [Address.from_dto(item) for item in raw_addresses]
            incoming_templates = [RideTemplate.from_dto(item) for item in raw_templates]
        except (ValueError, TypeError) as exc:
            raise SyncError(f"Malformed record in TD-Assist sync response: {exc}") from exc

        # 4. Pre-sync hot SQLite backup when changes are flowing
        backup_path = ""
        if self.config.backup_before_sync and (
            outgoing_addresses or outgoing_templates or incoming_addresses or incoming_templates
        ):
            backup_path = str(db.create_backup(max_backups=self.config.max_backups))

        # 5. Atomic transactional LWW merge + cursor update
        addr_applied, tpl_applied = db.merge_directory_from_server(
            incoming_addresses,
            incoming_templates,
            server_time,
        )
        db.set_sync_state("last_local_directory_push_at", str(push_capture_time))

        return DirectorySyncResult(
            server_time=server_time,
            addresses_sent=len(outgoing_addresses),
            templates_sent=len(outgoing_templates),
            addresses_received=len(incoming_addresses),
            templates_received=len(incoming_templates),
            addresses_applied_locally=addr_applied,
            templates_applied_locally=tpl_applied,
            backup_path=backup_path,
            profile=profile,
        )

    def sync_pre_orders_for_device(
        self, db: TdaDatabase, device: PairedDevice
    ) -> PreOrdersSyncResult:
        """Two-way driver-scoped LWW sync for Pre-Orders (gracefully skips on HTTP 404)."""
        if not device.is_allowed:
            raise SyncError(
                f"Device '{device.label}' is disabled by Admin and cannot sync."
            )

        last_server_sync_at = int(device.last_preorders_sync_at)
        last_local_push_at = int(device.last_local_preorders_push_at)
        push_capture_time = now_ms()

        outgoing_orders = db.get_pre_orders_modified_since(
            since_ms=last_local_push_at,
            employee_uuid=device.employee_uuid,
            include_unassigned=True,
        )

        request_body = {
            "lastSyncAt": last_server_sync_at,
            "scopeEmployeeUuid": device.employee_uuid,
            "preOrders": [o.to_dto() for o in outgoing_orders],
        }
        try:
            response = self._request_json(
                "POST",
                "/api/v1/sync/preorders",
                payload=request_body,
                authenticated=True,
            )
        except SyncError as exc:
            if exc.status_code == 404:
                return PreOrdersSyncResult(server_time=0, supported=False)
            raise

        server_time = int(response.get("serverTime") or now_ms())
        raw_orders = response.get("preOrders") or []
        if not isinstance(raw_orders, list):
            raise SyncError("Invalid pre-orders sync response: expected list.")

        try:
            incoming_orders = [PreOrder.from_dto(item) for item in raw_orders]
        except (ValueError, TypeError) as exc:
            raise SyncError(f"Malformed PreOrder record in TD-Assist response: {exc}") from exc

        applied = db.merge_pre_orders_for_device(
            device_uuid=device.uuid,
            orders=incoming_orders,
            server_time=server_time,
            local_push_time=push_capture_time,
        )

        return PreOrdersSyncResult(
            server_time=server_time,
            supported=True,
            preorders_sent=len(outgoing_orders),
            preorders_received=len(incoming_orders),
            preorders_applied_locally=applied,
        )

    def sync_shifts_for_device(
        self,
        db: TdaDatabase,
        device: PairedDevice,
        include_active: bool = False,
        create_backup_if_needed: bool = True,
    ) -> ShiftsSyncResult:
        """One-way pull of Shifts + Events from TD-Assist (gracefully skips on HTTP 404)."""
        if not device.is_allowed:
            raise SyncError(
                f"Device '{device.label}' is disabled by Admin and cannot sync."
            )

        since = int(device.last_shifts_sync_at)
        inc_str = "true" if include_active else "false"
        path = f"/api/v1/shifts?since={since}&includeActive={inc_str}"
        try:
            response = self._request_json("GET", path, authenticated=True)
        except SyncError as exc:
            if exc.status_code == 404:
                return ShiftsSyncResult(server_time=0, supported=False)
            raise

        server_time = int(response.get("serverTime") or now_ms())
        raw_shifts = response.get("shifts") or []
        if not isinstance(raw_shifts, list):
            raise SyncError("Invalid shifts export response: expected list.")

        try:
            incoming_shifts = [Shift.from_dto(item) for item in raw_shifts]
        except (ValueError, TypeError) as exc:
            raise SyncError(f"Malformed Shift record in TD-Assist response: {exc}") from exc

        if create_backup_if_needed and self.config.backup_before_sync and incoming_shifts:
            db.create_backup(max_backups=self.config.max_backups)

        imported, updated, skipped = db.import_shifts_for_device(
            device_uuid=device.uuid,
            employee_uuid=device.employee_uuid,
            device_id=device.device_id,
            shifts=incoming_shifts,
            server_time=server_time,
        )

        return ShiftsSyncResult(
            server_time=server_time,
            supported=True,
            shifts_received=len(incoming_shifts),
            shifts_imported=imported,
            shifts_updated=updated,
            shifts_skipped_edited=skipped,
        )

    def sync_all_for_device(
        self, db: TdaDatabase, device: PairedDevice
    ) -> CombinedDeviceSyncResult:
        """Sync Directory (Contacts & Templates) + Pre-Orders + Shifts for a paired device."""
        dir_res = self.sync_directory_for_device(db, device)
        fresh_device = db.get_device(device.uuid) or device
        pre_res = self.sync_pre_orders_for_device(db, fresh_device)
        fresh_device2 = db.get_device(device.uuid) or fresh_device
        shifts_res = self.sync_shifts_for_device(
            db,
            fresh_device2,
            include_active=False,
            create_backup_if_needed=not bool(dir_res.backup_path),
        )
        return CombinedDeviceSyncResult(
            directory=dir_res, preorders=pre_res, shifts=shifts_res
        )

    def sync_directory_for_device(
        self, db: TdaDatabase, device: PairedDevice
    ) -> DirectorySyncResult:
        """Two-way LWW sync of shared Contacts & Templates using per-device cursors."""
        if not device.is_allowed:
            raise SyncError(
                f"Device '{device.label}' is disabled by Admin and cannot sync."
            )

        ping_info = self.ping()
        _ensure_device_id_matches(device, ping_info)
        db.update_device_endpoint(
            device.uuid,
            host=self.config.host,
            port=self.config.port,
            real_device_id=ping_info.device_id,
            device_name=ping_info.device_name,
        )

        profile = self.fetch_profile()
        db.save_profile(profile)

        last_server_sync_at = int(device.last_directory_sync_at)
        last_local_push_at = int(device.last_local_directory_push_at)
        push_capture_time = now_ms()

        outgoing_addresses = db.get_addresses_modified_since(last_local_push_at)
        outgoing_templates = db.get_ride_templates_modified_since(last_local_push_at)

        request_body = {
            "lastSyncAt": last_server_sync_at,
            "addresses": [a.to_dto() for a in outgoing_addresses],
            "rideTemplates": [t.to_dto() for t in outgoing_templates],
        }
        response = self._request_json(
            "POST",
            "/api/v1/sync/directory",
            payload=request_body,
            authenticated=True,
        )

        server_time = int(response.get("serverTime") or now_ms())
        raw_addresses = response.get("addresses") or []
        raw_templates = response.get("rideTemplates") or []
        if not isinstance(raw_addresses, list) or not isinstance(raw_templates, list):
            raise SyncError("Invalid directory sync response: expected lists.")

        try:
            incoming_addresses = [Address.from_dto(item) for item in raw_addresses]
            incoming_templates = [RideTemplate.from_dto(item) for item in raw_templates]
        except (ValueError, TypeError) as exc:
            raise SyncError(f"Malformed record in TD-Assist sync response: {exc}") from exc

        backup_path = ""
        if self.config.backup_before_sync and (
            outgoing_addresses or outgoing_templates or incoming_addresses or incoming_templates
        ):
            backup_path = str(db.create_backup(max_backups=self.config.max_backups))

        addr_applied, tpl_applied = db.merge_directory_for_device(
            device_uuid=device.uuid,
            addresses=incoming_addresses,
            templates=incoming_templates,
            server_time=server_time,
            local_push_time=push_capture_time,
        )

        return DirectorySyncResult(
            server_time=server_time,
            addresses_sent=len(outgoing_addresses),
            templates_sent=len(outgoing_templates),
            addresses_received=len(incoming_addresses),
            templates_received=len(incoming_templates),
            addresses_applied_locally=addr_applied,
            templates_applied_locally=tpl_applied,
            backup_path=backup_path,
            profile=profile,
        )

    def sync_pre_orders_for_device(
        self, db: TdaDatabase, device: PairedDevice
    ) -> PreOrdersSyncResult:
        """Two-way driver-scoped LWW sync for Pre-Orders (gracefully skips on HTTP 404)."""
        if not device.is_allowed:
            raise SyncError(
                f"Device '{device.label}' is disabled by Admin and cannot sync."
            )

        last_server_sync_at = int(device.last_preorders_sync_at)
        last_local_push_at = int(device.last_local_preorders_push_at)
        push_capture_time = now_ms()

        outgoing_orders = db.get_pre_orders_modified_since(
            since_ms=last_local_push_at,
            employee_uuid=device.employee_uuid,
            include_unassigned=True,
        )

        request_body = {
            "lastSyncAt": last_server_sync_at,
            "scopeEmployeeUuid": device.employee_uuid,
            "preOrders": [o.to_dto() for o in outgoing_orders],
        }
        try:
            response = self._request_json(
                "POST",
                "/api/v1/sync/preorders",
                payload=request_body,
                authenticated=True,
            )
        except SyncError as exc:
            if exc.status_code == 404:
                return PreOrdersSyncResult(server_time=0, supported=False)
            raise

        server_time = int(response.get("serverTime") or now_ms())
        raw_orders = response.get("preOrders") or []
        if not isinstance(raw_orders, list):
            raise SyncError("Invalid pre-orders sync response: expected list.")

        try:
            incoming_orders = [PreOrder.from_dto(item) for item in raw_orders]
        except (ValueError, TypeError) as exc:
            raise SyncError(f"Malformed PreOrder record in TD-Assist response: {exc}") from exc

        applied = db.merge_pre_orders_for_device(
            device_uuid=device.uuid,
            orders=incoming_orders,
            server_time=server_time,
            local_push_time=push_capture_time,
        )

        return PreOrdersSyncResult(
            server_time=server_time,
            supported=True,
            preorders_sent=len(outgoing_orders),
            preorders_received=len(incoming_orders),
            preorders_applied_locally=applied,
        )

    def sync_shifts_for_device(
        self,
        db: TdaDatabase,
        device: PairedDevice,
        include_active: bool = False,
        create_backup_if_needed: bool = True,
    ) -> ShiftsSyncResult:
        """One-way pull of Shifts + Events from TD-Assist (gracefully skips on HTTP 404)."""
        if not device.is_allowed:
            raise SyncError(
                f"Device '{device.label}' is disabled by Admin and cannot sync."
            )

        since = int(device.last_shifts_sync_at)
        inc_str = "true" if include_active else "false"
        path = f"/api/v1/shifts?since={since}&includeActive={inc_str}"
        try:
            response = self._request_json("GET", path, authenticated=True)
        except SyncError as exc:
            if exc.status_code == 404:
                return ShiftsSyncResult(server_time=0, supported=False)
            raise

        server_time = int(response.get("serverTime") or now_ms())
        raw_shifts = response.get("shifts") or []
        if not isinstance(raw_shifts, list):
            raise SyncError("Invalid shifts export response: expected list.")

        try:
            incoming_shifts = [Shift.from_dto(item) for item in raw_shifts]
        except (ValueError, TypeError) as exc:
            raise SyncError(f"Malformed Shift record in TD-Assist response: {exc}") from exc

        if create_backup_if_needed and self.config.backup_before_sync and incoming_shifts:
            db.create_backup(max_backups=self.config.max_backups)

        imported, updated, skipped = db.import_shifts_for_device(
            device_uuid=device.uuid,
            employee_uuid=device.employee_uuid,
            device_id=device.device_id,
            shifts=incoming_shifts,
            server_time=server_time,
        )

        return ShiftsSyncResult(
            server_time=server_time,
            supported=True,
            shifts_received=len(incoming_shifts),
            shifts_imported=imported,
            shifts_updated=updated,
            shifts_skipped_edited=skipped,
        )

    def sync_all_for_device(
        self, db: TdaDatabase, device: PairedDevice
    ) -> CombinedDeviceSyncResult:
        """Sync Directory (Contacts & Templates) + Pre-Orders + Shifts for a paired device."""
        dir_res = self.sync_directory_for_device(db, device)
        fresh_device = db.get_device(device.uuid) or device
        pre_res = self.sync_pre_orders_for_device(db, fresh_device)
        fresh_device2 = db.get_device(device.uuid) or fresh_device
        shifts_res = self.sync_shifts_for_device(
            db,
            fresh_device2,
            include_active=False,
            create_backup_if_needed=not bool(dir_res.backup_path),
        )
        return CombinedDeviceSyncResult(
            directory=dir_res, preorders=pre_res, shifts=shifts_res
        )


def _ensure_device_id_matches(device: PairedDevice, ping_info: PingInfo) -> None:
    """Protect against syncing the wrong driver's phone if DHCP swapped IPs."""
    stored_id = device.device_id.strip()
    remote_id = ping_info.device_id.strip()
    if stored_id and not stored_id.startswith("legacy:") and remote_id and stored_id != remote_id:
        raise SyncError(
            "A different TD-Assist phone answered at this IP address. "
            "Make sure your assigned phone is connected to Wi-Fi and try again."
        )


def check_device_online(
    db: TdaDatabase,
    device: PairedDevice,
    allow_lan_scan: bool = False,
) -> tuple[bool, PingInfo | None, str]:
    """Check whether a paired device is currently reachable on Wi-Fi.

    If `allow_lan_scan` is True and the cached IP is unreachable (e.g. DHCP changed),
    attempts LAN discovery and automatically updates `device.last_host` when matched
    by `device_id`.
    """
    if not device.is_allowed:
        return False, None, "Disabled by Admin"

    if device.last_host.strip():
        client = TdaSyncClient.from_device(device, timeout_seconds=2)
        try:
            ping_info = client.ping()
            _ensure_device_id_matches(device, ping_info)
            db.update_device_endpoint(
                device.uuid,
                host=device.last_host,
                port=device.port,
                real_device_id=ping_info.device_id,
                device_name=ping_info.device_name,
            )
            return True, ping_info, ""
        except SyncError as exc:
            last_err = str(exc)
    else:
        last_err = "No IP recorded yet"

    if not allow_lan_scan:
        return False, None, last_err

    # Re-discover on LAN (only safe to auto-rebind when we have a real device_id)
    stored_id = device.device_id.strip()
    if not stored_id or stored_id.startswith("legacy:"):
        return False, None, last_err

    discovered = discover_td_assist(timeout_seconds=1.2, http_port=device.port)
    for cand in discovered:
        if cand.device_id == stored_id:
            db.update_device_endpoint(
                device.uuid,
                host=cand.host,
                port=cand.http_port,
                real_device_id=cand.device_id,
                device_name=cand.device_name,
            )
            ping_info = PingInfo(
                service="td-assist",
                api_version=cand.api_version,
                app_version="",
                server_time=now_ms(),
                pairing_open=cand.pairing_open,
                device_id=cand.device_id,
                device_name=cand.device_name,
            )
            return True, ping_info, ""

    return False, None, "Offline"
