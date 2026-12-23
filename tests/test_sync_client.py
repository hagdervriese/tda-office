"""End-to-end tests for TdaSyncClient against a local SYNC-CONTRACT v1 mock server."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tda_office.core.config import AppConfig
from tda_office.core.database import TdaDatabase
from tda_office.core.models import (
    Address,
    Employee,
    PairedDevice,
    PreOrder,
    RideTemplate,
    SyncError,
    now_ms,
)
from tda_office.core.sync_client import (
    DISCOVERY_PROBE,
    TdaSyncClient,
    check_device_online,
    discover_td_assist,
)


class _MockTdAssistState:
    """In-memory mock of TD-Assist's Android server following SYNC-CONTRACT v1."""

    def __init__(
        self,
        token: str = "test-pair-token",
        api_version: int = 1,
        device_id: str = "dev-uuid-aaaa",
        device_name: str = "Mock Pixel",
    ) -> None:
        self.token = token
        self.api_version = api_version
        self.device_id = device_id
        self.device_name = device_name
        self.pairing_open = False
        self.preorders_enabled = True
        self.addresses: dict[str, dict[str, Any]] = {}
        self.templates: dict[str, dict[str, Any]] = {}
        self.preorders: dict[str, dict[str, Any]] = {}
        self.profile: dict[str, Any] = {
            "companyName": "Taxi & Mietwagen Test",
            "driverName": "Tester, Hans",
            "driverId": "112",
            "vehicleNumber": "WG12, LER-MO 255",
            "currency": "EUR",
            "pricingPlan": {"global": {"addonPrice": 5.0}},
        }


def _make_handler(state: _MockTdAssistState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if self.headers.get("Authorization") != f"Bearer {state.token}":
                self._send_json(
                    401,
                    {"error": "UNAUTHORIZED", "message": "Invalid pairing token."},
                )
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/api/v1/ping":
                self._send_json(
                    200,
                    {
                        "service": "td-assist",
                        "apiVersion": state.api_version,
                        "appVersion": "1.2.0",
                        "serverTime": now_ms(),
                        "pairingOpen": state.pairing_open,
                        "deviceId": state.device_id,
                        "deviceName": state.device_name,
                    },
                )
                return
            if self.path == "/api/v1/profile":
                if not self._check_auth():
                    return
                self._send_json(200, state.profile)
                return
            self._send_json(404, {"error": "NOT_FOUND", "message": "Unknown path"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/v1/pair":
                if not state.pairing_open:
                    self._send_json(
                        403,
                        {
                            "error": "PAIRING_CLOSED",
                            "message": "Pairing window is not active.",
                        },
                    )
                    return
                state.pairing_open = False  # single-use!
                self._send_json(
                    200,
                    {
                        "syncToken": state.token,
                        "deviceId": state.device_id,
                        "deviceName": state.device_name,
                        "apiVersion": state.api_version,
                        "appVersion": "1.2.0",
                        "driverName": state.profile["driverName"],
                        "companyName": state.profile["companyName"],
                    },
                )
                return
            if self.path == "/api/v1/sync/preorders":
                if not state.preorders_enabled:
                    self._send_json(404, {"error": "NOT_FOUND", "message": "Pre-orders not enabled"})
                    return
                if not self._check_auth():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                last_sync_at = int(payload.get("lastSyncAt") or 0)
                server_time = now_ms()

                outgoing = [
                    dict(o)
                    for o in state.preorders.values()
                    if int(o["updatedAt"]) > last_sync_at
                ]
                outgoing_uuids = {o["uuid"] for o in outgoing}
                upserted = 0
                for item in payload.get("preOrders") or []:
                    uid = item["uuid"]
                    existing = state.preorders.get(uid)
                    if existing is None or int(item["updatedAt"]) > int(existing["updatedAt"]):
                        state.preorders[uid] = dict(item)
                        upserted += 1
                    elif uid not in outgoing_uuids:
                        outgoing.append(dict(existing))
                        outgoing_uuids.add(uid)

                self._send_json(
                    200,
                    {
                        "serverTime": server_time,
                        "preOrders": outgoing,
                        "applied": {"preOrdersUpserted": upserted},
                    },
                )
                return
            if self.path != "/api/v1/sync/directory":
                self._send_json(404, {"error": "NOT_FOUND", "message": "Unknown path"})
                return
            if not self._check_auth():
                return

            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            last_sync_at = int(payload.get("lastSyncAt") or 0)
            server_time = now_ms()

            # Snapshot Android changes since lastSyncAt
            outgoing_addrs = [
                dict(a)
                for a in state.addresses.values()
                if int(a["updatedAt"]) > last_sync_at
            ]
            outgoing_tpls = [
                dict(t)
                for t in state.templates.values()
                if int(t["updatedAt"]) > last_sync_at
            ]
            outgoing_addr_uuids = {a["uuid"] for a in outgoing_addrs}
            outgoing_tpl_uuids = {t["uuid"] for t in outgoing_tpls}

            addr_upserted = 0
            for item in payload.get("addresses") or []:
                uid = item["uuid"]
                existing = state.addresses.get(uid)
                if existing is None or int(item["updatedAt"]) > int(existing["updatedAt"]):
                    state.addresses[uid] = dict(item)
                    addr_upserted += 1
                elif uid not in outgoing_addr_uuids:
                    # Server version is newer -> send back so PC converges
                    outgoing_addrs.append(dict(existing))
                    outgoing_addr_uuids.add(uid)

            tpl_upserted = 0
            for item in payload.get("rideTemplates") or []:
                uid = item["uuid"]
                existing = state.templates.get(uid)
                if existing is None or int(item["updatedAt"]) > int(existing["updatedAt"]):
                    state.templates[uid] = dict(item)
                    tpl_upserted += 1
                elif uid not in outgoing_tpl_uuids:
                    outgoing_tpls.append(dict(existing))
                    outgoing_tpl_uuids.add(uid)

            self._send_json(
                200,
                {
                    "serverTime": server_time,
                    "addresses": outgoing_addrs,
                    "rideTemplates": outgoing_tpls,
                    "applied": {
                        "addressesUpserted": addr_upserted,
                        "templatesUpserted": tpl_upserted,
                    },
                },
            )

    return Handler


class SyncClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = TdaDatabase(
            db_path=root / "tda_office.db",
            backup_dir=root / "backups",
        )
        self.state = _MockTdAssistState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.config = AppConfig(
            host="127.0.0.1",
            port=self.port,
            sync_token="test-pair-token",
            timeout_seconds=5,
            backup_before_sync=True,
        )

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_ping_and_auth_check(self) -> None:
        client = TdaSyncClient(self.config)
        ping, profile = client.test_connection()
        self.assertEqual(ping.service, "td-assist")
        self.assertEqual(ping.api_version, 1)
        self.assertEqual(profile.driver_id, "112")

        bad_cfg = AppConfig(host="127.0.0.1", port=self.port, sync_token="wrong")
        with self.assertRaises(SyncError) as ctx:
            TdaSyncClient(bad_cfg).test_connection()
        self.assertEqual(ctx.exception.status_code, 401)

    def test_two_way_sync_conflicts_and_soft_deletes(self) -> None:
        t0 = now_ms() - 10_000

        # Seed 1 contact + 1 template on Android mock server
        android_addr = Address(
            uuid="11111111-1111-4111-8111-111111111111",
            first_name="Erika",
            last_name="Muster",
            postal_code="12345",
            city="Musterdorf",
            street="Hauptstrase",  # typo to be corrected on PC!
            house_number="12",
            last_selected_date=t0,
            updated_at=t0,
        )
        android_tpl = RideTemplate(
            uuid="22222222-2222-4222-8222-222222222222",
            template_name="Muster → Klinikum",
            payer="Krankenversicherung",
            passenger="Muster",
            start_address="Hauptstrase 12",
            destination_address="Klinikum Musterstadt",
            type_payment="Invoice",
            updated_at=t0,
        )
        self.state.addresses[android_addr.uuid] = android_addr.to_dto()
        self.state.templates[android_tpl.uuid] = android_tpl.to_dto()

        # Seed 1 PC-only contact before first sync
        pc_addr = Address(
            uuid="33333333-3333-4333-8333-333333333333",
            first_name="Johann",
            last_name="Harms",
            street="Rathausstr",
            house_number="5",
            city="Musterstadt",
            updated_at=t0,
        )
        self.db.save_address(pc_addr, touch_updated_at=False)

        # --- Sync 1: Full initial two-way sync ---
        client = TdaSyncClient(self.config)
        res1 = client.sync_directory(self.db)
        self.assertEqual(res1.addresses_sent, 1)
        self.assertEqual(res1.addresses_applied_locally, 1)
        self.assertEqual(res1.templates_applied_locally, 1)
        self.assertTrue(Path(res1.backup_path).is_file())

        # Both sides now have both contacts + template
        self.assertEqual(len(self.db.list_addresses()), 2)
        self.assertEqual(len(self.state.addresses), 2)
        self.assertEqual(len(self.db.list_ride_templates()), 1)

        # --- PC fixes typo in Muster's street + soft-deletes Harms ---
        muster_pc = self.db.get_address(android_addr.uuid)
        assert muster_pc is not None
        muster_pc.street = "Hauptstraße"
        self.db.save_address(muster_pc, touch_updated_at=True)
        self.db.soft_delete_address(pc_addr.uuid)

        # --- Conflict: Both edit template, Android's edit is newer ---
        tpl_pc = self.db.get_ride_template(android_tpl.uuid)
        assert tpl_pc is not None
        tpl_pc.destination_address = "Old PC Edit"
        tpl_pc.updated_at = now_ms() + 100
        self.db.save_ride_template(tpl_pc, touch_updated_at=False)

        self.state.templates[android_tpl.uuid]["destinationAddress"] = "Klinikum Musterstadt (Newer)"
        self.state.templates[android_tpl.uuid]["updatedAt"] = now_ms() + 5000

        # --- Sync 2: Incremental sync ---
        res2 = client.sync_directory(self.db)
        self.assertEqual(res2.addresses_sent, 2)  # edited Muster + soft-deleted Harms

        # Android got the corrected street & soft-delete
        self.assertEqual(self.state.addresses[android_addr.uuid]["street"], "Hauptstraße")
        self.assertIsNotNone(self.state.addresses[pc_addr.uuid]["deletedAt"])

        # PC converged to Android's newer template edit
        tpl_after = self.db.get_ride_template(android_tpl.uuid)
        assert tpl_after is not None
        self.assertEqual(tpl_after.destination_address, "Klinikum Musterstadt (Newer)")

    def test_one_button_pairing_single_use_window(self) -> None:
        unpaired_cfg = AppConfig(host="127.0.0.1", port=self.port, sync_token="")
        client = TdaSyncClient(unpaired_cfg)

        # Closed window -> 403 PAIRING_CLOSED
        with self.assertRaises(SyncError) as ctx:
            client.pair()
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.error_code, "PAIRING_CLOSED")

        # Open window -> succeeds once and immediately closes
        self.state.pairing_open = True
        pair_res = client.pair(client_name="arch-test")
        self.assertEqual(pair_res.sync_token, "test-pair-token")
        self.assertEqual(pair_res.driver_name, "Tester, Hans")
        self.assertFalse(self.state.pairing_open)

        # Second attempt rejected automatically
        with self.assertRaises(SyncError) as ctx2:
            client.pair()
        self.assertEqual(ctx2.exception.status_code, 403)

    def test_udp_lan_discovery(self) -> None:
        udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_sock.bind(("127.0.0.1", 0))
        udp_port = udp_sock.getsockname()[1]
        udp_sock.settimeout(2.0)

        def responder() -> None:
            try:
                data, sender = udp_sock.recvfrom(1024)
                if data == DISCOVERY_PROBE:
                    reply = json.dumps(
                        {
                            "service": "td-assist",
                            "apiVersion": 1,
                            "httpPort": self.port,
                            "deviceName": "Mock Pixel",
                            "pairingOpen": True,
                        }
                    ).encode("utf-8")
                    udp_sock.sendto(reply, sender)
            finally:
                udp_sock.close()

        t = threading.Thread(target=responder, daemon=True)
        t.start()

        devices = discover_td_assist(
            timeout_seconds=1.0,
            udp_port=udp_port,
            broadcast_addr="127.0.0.1",
            enable_tcp_fallback=False,
        )
        t.join(timeout=2.0)
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].host, "127.0.0.1")
        self.assertEqual(devices[0].http_port, self.port)
        self.assertTrue(devices[0].pairing_open)

    def test_multi_device_cursors_mismatch_and_online_status(self) -> None:
        emp_a = self.db.save_employee(Employee(driver_id="101", last_name="Alpha"))
        dev_a = self.db.save_device(
            PairedDevice(
                device_id="dev-uuid-aaaa",
                device_name="Phone A",
                last_host="127.0.0.1",
                port=self.port,
                sync_token="test-pair-token",
                employee_uuid=emp_a.uuid,
                is_allowed=True,
            )
        )

        # Online status check succeeds for matching device_id
        online, ping_info, detail = check_device_online(self.db, dev_a)
        self.assertTrue(online)
        self.assertIsNotNone(ping_info)
        self.assertEqual(detail, "")

        # Seed a shared contact on PC and sync to Device A
        shared_contact = self.db.save_address(
            Address(last_name="SharedClient", street="Main St", city="Musterstadt")
        )
        res_a = TdaSyncClient.from_device(dev_a).sync_directory_for_device(self.db, dev_a)
        self.assertEqual(res_a.addresses_sent, 1)
        self.assertIn(shared_contact.uuid, self.state.addresses)

        # Device B with wrong device_id pointing at Device A's IP must be rejected!
        emp_b = self.db.save_employee(Employee(driver_id="102", last_name="Beta"))
        dev_b = self.db.save_device(
            PairedDevice(
                device_id="dev-uuid-bbbb",
                device_name="Phone B",
                last_host="127.0.0.1",
                port=self.port,
                sync_token="test-pair-token",
                employee_uuid=emp_b.uuid,
                is_allowed=True,
            )
        )
        with self.assertRaises(SyncError):
            TdaSyncClient.from_device(dev_b).sync_directory_for_device(self.db, dev_b)

        # Disabled device cannot sync or show online
        dev_a.is_allowed = False
        self.db.save_device(dev_a)
        online2, _ping2, detail2 = check_device_online(self.db, dev_a)
        self.assertFalse(online2)
        self.assertIn("Admin", detail2)
        with self.assertRaises(SyncError):
            TdaSyncClient.from_device(dev_a).sync_directory_for_device(self.db, dev_a)

    def test_preorders_two_way_driver_scoped_sync_and_404_fallback(self) -> None:
        emp_a = self.db.save_employee(Employee(driver_id="101", last_name="Alpha"))
        emp_b = self.db.save_employee(Employee(driver_id="102", last_name="Beta"))
        dev_a = self.db.save_device(
            PairedDevice(
                device_id="dev-uuid-aaaa",
                device_name="Phone A",
                last_host="127.0.0.1",
                port=self.port,
                sync_token="test-pair-token",
                employee_uuid=emp_a.uuid,
                is_allowed=True,
            )
        )

        # Seed: 1 order for emp_a, 1 unassigned pool order, 1 order for emp_b
        order_a = self.db.save_pre_order(
            PreOrder(
                pickup_time=now_ms() + 3_600_000,
                passenger="Client A",
                start_address="Street 1",
                destination_address="Hospital",
                employee_uuid=emp_a.uuid,
            )
        )
        order_pool = self.db.save_pre_order(
            PreOrder(
                pickup_time=now_ms() + 7_200_000,
                passenger="Pool Client",
                start_address="Street 2",
                destination_address="Station",
                employee_uuid=None,
            )
        )
        order_b = self.db.save_pre_order(
            PreOrder(
                pickup_time=now_ms() + 9_000_000,
                passenger="Client B (Other Driver)",
                start_address="Street 3",
                destination_address="Airport",
                employee_uuid=emp_b.uuid,
            )
        )

        # Graceful 404 fallback when Android doesn't have /api/v1/sync/preorders yet
        self.state.preorders_enabled = False
        combined_fallback = TdaSyncClient.from_device(dev_a).sync_all_for_device(self.db, dev_a)
        self.assertFalse(combined_fallback.preorders.supported)
        self.assertEqual(len(self.state.preorders), 0)

        # Enable Pre-Orders on mock Android server -> Sync 1 pushes only emp_a + pool (NOT emp_b!)
        self.state.preorders_enabled = True
        dev_a = self.db.get_device(dev_a.uuid)
        assert dev_a is not None
        combined1 = TdaSyncClient.from_device(dev_a).sync_all_for_device(self.db, dev_a)
        self.assertTrue(combined1.preorders.supported)
        self.assertEqual(combined1.preorders.preorders_sent, 2)
        self.assertIn(order_a.uuid, self.state.preorders)
        self.assertIn(order_pool.uuid, self.state.preorders)
        self.assertNotIn(order_b.uuid, self.state.preorders)

        # Driver completes order_a on the road in TD-Assist -> Sync 2 updates status on PC!
        self.state.preorders[order_a.uuid]["status"] = "COMPLETED"
        self.state.preorders[order_a.uuid]["updatedAt"] = now_ms() + 5000

        dev_a = self.db.get_device(dev_a.uuid)
        assert dev_a is not None
        combined2 = TdaSyncClient.from_device(dev_a).sync_all_for_device(self.db, dev_a)
        self.assertEqual(combined2.preorders.preorders_applied_locally, 1)
        updated_a = self.db.get_pre_order(order_a.uuid)
        assert updated_a is not None
        self.assertEqual(updated_a.status, "COMPLETED")

        # Cross-PC FK test: phone holds a PreOrder whose employeeUuid came from another PC!
        foreign_order = PreOrder(
            uuid="99999999-1111-4222-8333-444444444444",
            pickup_time=now_ms() + 12_000_000,
            passenger="From Other PC",
            start_address="Workstation St 1",
            destination_address="Daily PC Dest",
            employee_uuid="foreign-pc-emp-uuid-not-in-local-db",
            updated_at=now_ms() + 10_000,
        )
        self.state.preorders[foreign_order.uuid] = foreign_order.to_dto()

        dev_a = self.db.get_device(dev_a.uuid)
        assert dev_a is not None
        combined3 = TdaSyncClient.from_device(dev_a).sync_all_for_device(self.db, dev_a)
        self.assertGreaterEqual(combined3.preorders.preorders_applied_locally, 1)
        remapped = self.db.get_pre_order(foreign_order.uuid)
        assert remapped is not None
        self.assertEqual(remapped.employee_uuid, emp_a.uuid)


if __name__ == "__main__":
    unittest.main()
