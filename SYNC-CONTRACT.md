# TD-Assist ↔ TDA-Office — Sync Contract (v1)

> **Purpose:** Single source of truth shared between **TD-Assist** (Android, Kotlin/Room/Ktor) and **TDA-Office** (PC Companion, Python 3/PySide6/SQLite).
> Both repositories must conform to this contract so LAN sync works reliably with zero data loss or schema drift.

---

## 1. Architecture & Transport Overview

| Property | Specification |
| :--- | :--- |
| **Network Scope** | Local Wi-Fi only (driver's home / office zone; e.g. `breakZoneWifiSsid`) |
| **Server** | **TD-Assist** (`TdaWebServerService`, embedded Ktor CIO on TCP port `8080`) |
| **Client** | **TDA-Office** (Python 3 desktop app on Linux / KDE Plasma 6) |
| **Protocol** | HTTP/1.1 + `application/json; charset=utf-8` |
| **Base Path** | `/api/v1` (existing HTML views at `/` and `/?export=true` remain untouched) |
| **Timestamps** | UTC Unix epoch **milliseconds** (`Long` / JSON integer) everywhere |
| **Currency & Numbers** | Plain JSON numbers (`Double`), dot decimal separator (e.g. `55.55`). Currency code comes from profile (`"EUR"`). |
| **Authentication** | Static pairing token sent via `Authorization: Bearer <token>` on all endpoints except `GET /api/v1/ping` and `POST /api/v1/pair` (only active during a 60s user-initiated pairing window) |
| **LAN Auto-Discovery** | Optional UDP broadcast on port `8081` (`"TDA-DISCOVER-V1"`) so `tda-office` finds the phone's IP automatically |

### Error Response Format
All non-`2xx` responses MUST return JSON:
```json
{
  "error": "UNAUTHORIZED",
  "message": "Missing or invalid bearer token."
}
```
Standard HTTP status codes:
* `200 OK` — Success
* `400 Bad Request` — Malformed JSON or missing required field (`INVALID_PAYLOAD`)
* `401 Unauthorized` — Missing or wrong pairing token (`UNAUTHORIZED`)
* `404 Not Found` — Unknown resource (`NOT_FOUND`)
* `500 Internal Server Error` — Unexpected server error (`INTERNAL_ERROR`)

---

## 2. Shared Cross-Device Rules

### 2.1 Identity & Sync Metadata
Every synced entity (`Shift`, `ShiftEvent`, `Address`, `RideTemplate`) MUST carry:

| Field | Type | Description |
| :--- | :--- | :--- |
| `uuid` | `String` | Standard UUIDv4 (lowercase, e.g. `"550e8400-e29b-41d4-a716-446655440000"`). Immutable once created. |
| `updatedAt` | `Long` | UTC epoch ms of the last creation or modification. |
| `deletedAt` | `Long?` | `null` while active; UTC epoch ms when soft-deleted (tombstone). |

* **Why UUIDs:** Android's current SQLite `AUTOINCREMENT` integers (`1, 2, 3`) collide across devices, and using `ShiftEntity.startTime` as a key breaks links if the driver corrects a shift's start time on the PC.
* **Android Migration Rule:** Existing rows in `tda_database` and `address_database` get backfilled with generated UUIDv4s and `updatedAt = System.currentTimeMillis()` (or `startTime` / `lastSelectedDate`) during a Room migration. Local integer PKs may remain internal to Android Room if desired, **as long as `uuid` is unique, indexed, persisted, and used on the wire**.

### 2.2 Sync Directions & Source of Truth

| Domain | Direction | Conflict / Ownership Rule |
| :--- | :--- | :--- |
| **Shifts & Shift Events** | **One-way (Android → PC)** | Android records raw shifts on the road. PC archives, edits, and finalizes them for reports. **PC MUST NEVER overwrite a locally edited/finalized shift on re-sync** unless the user explicitly chooses *"Re-import raw shift from phone"*. |
| **Addresses (Contacts)** | **Two-way (Android ↔ PC)** | Last-Write-Wins (LWW) by `updatedAt` per `uuid`. Soft deletes (`deletedAt != null`) propagate both ways. |
| **Ride Templates** | **Two-way (Android ↔ PC)** | Last-Write-Wins (LWW) by `updatedAt` per `uuid`. Soft deletes (`deletedAt != null`) propagate both ways. |
| **Pre-Orders** | **Two-way, Driver-Scoped (PC ↔ Android)** | Created/managed in `tda-office`; synced per driver (`employeeUuid` match or unassigned). Status updates (`COMPLETED` / `CANCELLED`) on the road sync back to PC via LWW on `updatedAt`. |
| **Driver Profile & Pricing Plan** | **Read-only v1 (Android → PC)** | PC pulls driver/company metadata and `TDAFullPricingPlan` so price recalculations and report headers stay aligned. *(PC → Android push is planned for v1.1.)* |

### 2.3 Single Source of Truth for `ShiftEvent` vs. `rideData`
Currently in Android Room, `clockPrice`, `paidPrice`, `deposit`, `startTime`, and `passenger`/`note` exist in both `ShiftEventEntity` and its embedded `TDArideData` JSON.

**On the wire (`ShiftEventDto`), there is NO duplication:**
* Event timing, distance, type, and freeform note live on the top-level `ShiftEventDto`.
* All ride-specific fields (including `clockPrice`, `paidPrice`, `deposit`, `payer`, `passenger`, addresses, payment/vehicle enums, wait time, and GPS) live **exclusively inside `rideData`** (which is `null` for `BREAK`, `READINESS`, and standalone `WAITTIME` events).
* When Android serializes a `"TAXI"` event, if `rideData` is present, populate `clockPrice` / `paidPrice` / `deposit` from `rideData` (falling back to the top-level `ShiftEventEntity` columns if `rideData` has `0.0`).
* **Invoice Payment Rule (`typePayment == "Invoice"`):** On invoice rides, the driver provides the service but does not collect the full invoice payment (`paidPrice` MUST be `0.0`). Any partial payment/co-pay collected by the driver is recorded in `deposit`. `clockPrice` is retained strictly as an estimated job-worth / efficiency reference. `tda-office` enforces `paidPrice = 0.0` for all `Invoice` rides on import and edit.

---

## 3. Shared JSON Schemas

### 3.1 Enums (Exact Wire Strings)
* **Event Type (`ShiftEventDto.type`):** `"TAXI"` | `"BREAK"` | `"READINESS"` | `"WAITTIME"`
* **Vehicle Type (`RideDataDto.typeVehicle` / `PreOrderDto.typeVehicle`):** `"Taxi"` | `"TaxiBus"` | `"WheelchairTaxi"`
* **Payment Type (`RideDataDto.typePayment` / `PreOrderDto.typePayment`):** `"Cash"` | `"FixedPrice"` | `"Invoice"`
* **Pre-Order Status (`PreOrderDto.status`):** `"OPEN"` | `"COMPLETED"` | `"CANCELLED"`

---

### 3.2 `ShiftWithEventsDto`
```json
{
  "uuid": "c4f1d2a0-8e34-4b9b-9a1e-111111111111",
  "startTime": 1789011900000,
  "endTime": 1789044300000,
  "companyName": "Taxi & Mietwagen Muster",
  "driverName": "Mustermann, Max",
  "driverId": "112",
  "vehicleNumber": "WG12, LER-MO 255",
  "vehicleCounterStart": 123456.0,
  "vehicleCounterEnd": 123789.0,
  "clockCounterStart": 54000.0,
  "clockCounterEnd": 54310.5,
  "clockCounterUsedStart": 31000.0,
  "clockCounterUsedEnd": 31198.2,
  "ridesCounterStart": 1200,
  "ridesCounterEnd": 1214,
  "priceCounterStart": 45210.50,
  "priceCounterEnd": 45602.45,
  "updatedAt": 1789044315000,
  "deletedAt": null,
  "events": [
    {
      "uuid": "e9a2b3c4-1111-4222-8333-222222222222",
      "shiftUuid": "c4f1d2a0-8e34-4b9b-9a1e-111111111111",
      "type": "TAXI",
      "startTime": 1789013700000,
      "endTime": 1789015500000,
      "distanceMeters": 14200.0,
      "note": "",
      "updatedAt": 1789015505000,
      "deletedAt": null,
      "rideData": {
        "payer": "Krankenversicherung",
        "passenger": "Muster",
        "start": "Hauptstrasse 12",
        "destination": "Klinikum Musterstadt",
        "waitTimeSeconds": 3600,
        "typeVehicle": "Taxi",
        "typePayment": "Invoice",
        "isBulky": false,
        "clockPrice": 55.55,
        "paidPrice": 0.0,
        "deposit": 0.0,
        "startLat": 53.1842,
        "startLng": 7.2715,
        "endLat": 53.2315,
        "endLng": 7.4521,
        "waitStops": [
          {
            "startTime": 1789014000000,
            "endTime": 1789014960000,
            "location": "Apotheke am Markt, Musterstadt",
            "lat": 53.2314,
            "lng": 7.4521
          }
        ]
      }
    },
    {
      "uuid": "f1a2b3c4-1111-4222-8333-333333333333",
      "shiftUuid": "c4f1d2a0-8e34-4b9b-9a1e-111111111111",
      "type": "BREAK",
      "startTime": 1789020000000,
      "endTime": 1789021800000,
      "distanceMeters": 0.0,
      "note": "",
      "updatedAt": 1789021801000,
      "deletedAt": null,
      "rideData": null
    }
  ]
}
```
* `endTime` is `null` if the shift is still active on the phone.
* `rideData.waitStops` *(optional, defaults to `[]` if omitted or `null`)* records explicit customer-requested wait stops during or at the end of a `TAXI` ride without modifying taximeter `waitTimeSeconds` / `clockPrice` mechanics:
  * Each `WaitStopDto` holds `startTime` (epoch ms), `endTime` (epoch ms, auto-closed to ride `endTime` if the ride ends while waiting), `location` (optional human-readable place/address string), and optional `lat` / `lng` GPS coordinates.
  * Duration is computed on demand as `max(0, endTime - startTime)`.
  * Backwards-compatible: older records without `waitStops` are treated as an empty list `[]`.

---

### 3.3 `AddressDto`
```json
{
  "uuid": "a1b2c3d4-0000-4000-8000-444444444444",
  "firstName": "Erika",
  "lastName": "Muster",
  "postalCode": "12345",
  "city": "Musterdorf",
  "street": "Hauptstrasse",
  "houseNumber": "12",
  "lastSelectedDate": 1789013700000,
  "updatedAt": 1789013700000,
  "deletedAt": null
}
```

---

### 3.4 `RideTemplateDto`
```json
{
  "uuid": "b1b2c3d4-0000-4000-8000-555555555555",
  "templateName": "Muster → Klinikum",
  "payer": "Krankenversicherung",
  "passenger": "Muster",
  "startAddress": "Hauptstrasse 12, Musterdorf",
  "destinationAddress": "Klinikum Musterstadt",
  "typePayment": "Invoice",
  "updatedAt": 1789013700000,
  "deletedAt": null
}
```

---

### 3.5 `ProfileAndPricingDto`
```json
{
  "companyName": "Taxi & Mietwagen Muster",
  "driverName": "Mustermann, Max",
  "driverId": "112",
  "vehicleNumber": "WG12, LER-MO 255",
  "currency": "EUR",
  "pricingPlan": {
    "tariffs": {
      "Taxi": {
        "vehicleType": "Taxi",
        "deploymentPrice": 6.0,
        "distancePricePerKm": 2.3,
        "waitTimePricePerHour": 40.0,
        "minimumPrice": 0.0
      },
      "TaxiBus": {
        "vehicleType": "TaxiBus",
        "deploymentPrice": 8.0,
        "distancePricePerKm": 2.6,
        "waitTimePricePerHour": 40.0,
        "minimumPrice": 0.0
      },
      "WheelchairTaxi": {
        "vehicleType": "WheelchairTaxi",
        "deploymentPrice": 8.0,
        "distancePricePerKm": 2.6,
        "waitTimePricePerHour": 40.0,
        "minimumPrice": 0.0
      }
    },
    "global": {
      "addonPrice": 5.0,
      "nightSundaySurchargePercent": 0.0,
      "nightBegin": "22:00",
      "nightEnd": "06:00"
    }
  }
}
```

---

### 3.6 `PreOrderDto` *(Two-Way Synced via `/api/v1/sync/preorders`)*
```json
{
  "uuid": "d4e5f6a7-0000-4000-8000-666666666666",
  "pickupTime": 1789100100000,
  "passenger": "Muster, Erika",
  "phone": "+49 170 123456",
  "payer": "Krankenversicherung",
  "startAddress": "Hauptstraße 12, 12345 Musterdorf",
  "destinationAddress": "Klinikum Musterstadt",
  "typeVehicle": "Taxi",
  "typePayment": "Invoice",
  "isBulky": false,
  "reminderMinutes": 15,
  "status": "OPEN",
  "employeeUuid": "99999999-0000-4000-8000-111111111111",
  "notes": "Ring bell 2nd floor; return pickup ~14:00",
  "updatedAt": 1789050000000,
  "deletedAt": null
}
```

---

## 4. REST API Endpoints (`TdaWebServerService`)

### 4.1 `GET /api/v1/ping` *(Unauthenticated)*
Used by `tda-office` to check reachability, API compatibility, and identify which phone answered.

**Response `200 OK`:**
```json
{
  "service": "td-assist",
  "apiVersion": 1,
  "appVersion": "1.0.0",
  "serverTime": 1789050000000,
  "pairingOpen": false,
  "deviceId": "7d9c2f10-3a4b-4c5d-8e6f-999999999999",
  "deviceName": "Pixel 8"
}
```
*(Note: `deviceId` is a persistent UUIDv4 generated once in Android `SettingsManager` so `tda-office` reliably identifies each driver's phone even when multiple phones share the office Wi-Fi or DHCP changes IPs. Optional for legacy compatibility.)*

---

### 4.1b LAN Auto-Discovery *(Optional, UDP Port `8081`)*
So the user doesn't have to type the phone's IP address:
* While `TdaWebServerService` is running, TD-Assist may listen on **UDP port `8081`** (bound to `0.0.0.0`).
* `tda-office` sends a UDP broadcast packet containing UTF-8 text `"TDA-DISCOVER-V1"` to `255.255.255.255:8081`.
* TD-Assist replies directly to the sender's UDP address/port with JSON:
```json
{
  "service": "td-assist",
  "apiVersion": 1,
  "httpPort": 8080,
  "deviceId": "7d9c2f10-3a4b-4c5d-8e6f-999999999999",
  "deviceName": "TD-Assist Phone",
  "pairingOpen": true
}
```
* `tda-office` reads the phone's LAN IP from the UDP sender address and fills in `host` + `httpPort` automatically. (Outbound TCP `/24` fallback and manual IP entry remain supported.)

---

### 4.1c `POST /api/v1/pair` *(Timed 60-Second Single-Use Pairing Window)*
Allows 1-button automatic token exchange without typing the `syncToken` manually.

**Lifecycle on TD-Assist (Android):**
1. The user taps **"Pair Office PC"** in TD-Assist.
2. TD-Assist opens an in-memory pairing window for **60 seconds** (`pairingExpiresAt = now + 60_000`).
3. If `POST /api/v1/pair` arrives while the window is closed or expired → return **`403 Forbidden`**:
```json
{
  "error": "PAIRING_CLOSED",
  "message": "Pairing mode is not active. Tap 'Pair Office PC' in TD-Assist first."
}
```
4. If `POST /api/v1/pair` arrives while the window is open:
   * Immediately **close the pairing window** (single-use!).
   * Return the active `syncToken` (generating one first if empty) plus the phone's persistent `deviceId` and `deviceName`.

**Request Body:**
```json
{
  "clientName": "arch-workstation"
}
```

**Response `200 OK`:**
```json
{
  "syncToken": "a1b2c3d4e5f6...",
  "deviceId": "7d9c2f10-3a4b-4c5d-8e6f-999999999999",
  "deviceName": "Pixel 8",
  "apiVersion": 1,
  "appVersion": "1.0.0",
  "driverName": "Mustermann, Max",
  "companyName": "Taxi & Mietwagen Muster"
}
```

---

### 4.2 `GET /api/v1/profile` *(Authenticated)*
Returns driver/company settings and the active `TDAFullPricingPlan` (`ProfileAndPricingDto`). Also serves as the pairing-token verification call.

**Response `200 OK`:** `ProfileAndPricingDto`

---

### 4.3 `GET /api/v1/shifts` *(Authenticated)*
One-way pull of shifts and their nested events from Android to PC.

**Query Parameters:**
* `since` (`Long`, optional, default `0`): Return shifts whose `shift.updatedAt > since` OR that contain any event with `event.updatedAt > since`.
* `includeActive` (`Boolean`, optional, default `false`): If `false`, exclude shifts where `endTime == null`.

**Response `200 OK`:**
```json
{
  "serverTime": 1789050000000,
  "shifts": [
    /* Array of ShiftWithEventsDto, ordered by startTime ASC */
  ]
}
```

**PC Import Rules (`tda-office`):**
1. Create an automatic local SQLite backup before importing if new data arrives.
2. For each incoming shift (`uuid`):
   * If not present locally → insert shift + events with local status `IMPORTED`, and optionally keep a copy of the raw incoming JSON for audit/reset.
   * If present locally and status is still `IMPORTED` (unedited on PC) and `incoming.updatedAt > local.updatedAt` → update cleanly.
   * If present locally and status is `REVIEWED` or `FINALIZED` (edited on PC) → **do NOT overwrite**; keep the PC edits intact and log it as skipped (the UI may offer a manual *"Reset to raw phone data"* action).
3. Persist `serverTime` as `lastShiftSyncAt`.

---

### 4.4 `POST /api/v1/sync/directory` *(Authenticated)*
Two-way sync for `addresses` and `rideTemplates`.

**Request Body:**
```json
{
  "lastSyncAt": 1789000000000,
  "addresses": [ /* AddressDto items changed on PC since lastSyncAt */ ],
  "rideTemplates": [ /* RideTemplateDto items changed on PC since lastSyncAt */ ]
}
```
*(On the very first sync, `tda-office` sends `"lastSyncAt": 0` along with all local items.)*

**Server Merge Algorithm (Android `TD-Assist`):**
1. Capture `serverTime = System.currentTimeMillis()`.
2. Snapshot all Android `addresses` and `rideTemplates` with `updatedAt > request.lastSyncAt` to return to the client.
3. For each incoming item in `request.addresses` and `request.rideTemplates`:
   * Look up existing row by `uuid`.
   * If not found → insert row (preserving its `uuid`, `updatedAt`, and `deletedAt`).
   * If found and `incoming.updatedAt > local.updatedAt` → update row in place (including `deletedAt` if soft-deleted).
   * If found and `incoming.updatedAt <= local.updatedAt` → keep Android's newer version (it will be included in the response so PC converges).
4. Return `200 OK`:
```json
{
  "serverTime": 1789050000000,
  "addresses": [ /* AddressDto items changed on Android since lastSyncAt (or newer on conflict) */ ],
  "rideTemplates": [ /* RideTemplateDto items changed on Android since lastSyncAt (or newer on conflict) */ ],
  "applied": {
    "addressesUpserted": 3,
    "templatesUpserted": 1
  }
}
```

**Client Merge Algorithm (`tda-office`):**
1. Apply every returned item from `response.addresses` and `response.rideTemplates` using the exact same LWW rule (`incoming.updatedAt >= local.updatedAt` → upsert).
2. Save `response.serverTime` as `lastDirectorySyncAt`.

*(Note: Soft-deleted rows with `deletedAt != null` are hidden in UI queries on both devices, kept for sync propagation, and may be purged after e.g. 90 days.)*

---

### 4.5 `POST /api/v1/sync/preorders` *(Authenticated)*
Two-way driver-scoped sync for `preOrders` (`PreOrderDto`, §3.6).

**Request Body:**
```json
{
  "lastSyncAt": 1789000000000,
  "scopeEmployeeUuid": "99999999-0000-4000-8000-111111111111",
  "preOrders": [ /* PreOrderDto items changed on PC since lastSyncAt for this driver (or unassigned) */ ]
}
```
*(On first sync, `tda-office` sends `"lastSyncAt": 0` with all matching local pre-orders. `scopeEmployeeUuid` is optional metadata identifying the driver assigned to this device.)*

**Server Merge Algorithm (Android `TD-Assist`):**
1. Capture `serverTime = System.currentTimeMillis()`.
2. Snapshot all Android `pre_orders` with `updatedAt > request.lastSyncAt` to return to `tda-office` (e.g., orders the driver marked `COMPLETED` or `CANCELLED` on the road).
3. For each incoming `PreOrderDto` in `request.preOrders`:
   * Look up existing row by `uuid`.
   * If not found → insert row (preserving `uuid`, `updatedAt`, `deletedAt`).
   * If found and `incoming.updatedAt > local.updatedAt` → update row in place and remove stale snapshot from the outgoing response map.
   * If found and `incoming.updatedAt <= local.updatedAt` → keep Android's newer version and ensure it is included in the response so PC converges.
4. Return `200 OK`:
```json
{
  "serverTime": 1789050000000,
  "preOrders": [ /* PreOrderDto items changed on Android since lastSyncAt (or newer on conflict) */ ],
  "applied": {
    "preOrdersUpserted": 4
  }
}
```

**Client Merge Algorithm (`tda-office`):**
1. Apply every returned `PreOrderDto` using the same LWW rule (`incoming.updatedAt >= local.updatedAt` → upsert).
2. Save `response.serverTime` as this device's `last_preorders_sync_at` and the pre-request PC timestamp as `last_local_preorders_push_at`.
3. **Backward Compatibility:** If `TD-Assist` returns `404 Not Found` (older build without Pre-Orders), `tda-office` gracefully skips Pre-Orders sync without failing Directory sync.

**Under-the-Hood Android Usage Notes (TD-Assist):**
* **Reminders:** Query active upcoming pre-orders (`deletedAt IS NULL AND status = 'OPEN' AND pickupTime > now`) and schedule/compute reminders at `pickupTime - reminderMinutes * 60_000`.
* **Temporary Ride Templates:** Any open `PreOrder` can be converted on the fly into a temporary ride template (`passenger`, `payer`, `startAddress`, `destinationAddress`, `typePayment`, `typeVehicle`, `isBulky`) when starting a ride, and marked `status = "COMPLETED", updatedAt = now` once picked up/finished so the completed status syncs back to `tda-office`.

---

## 5. Implementation Checklists

### 5.1 Android Studio (`TD-Assist`) Checklist
1. **Room Schema Migration (bump DB version `2 → 3`):**
   * `tda_database`: Add `uuid TEXT NOT NULL`, `updatedAt INTEGER NOT NULL`, `deletedAt INTEGER` to `shifts` and `shift_events` (backfill UUIDs for existing rows; add unique index on `uuid`). Remove unused `AddressEntity` from `TdaDatabase`.
   * `address_database`: Add `uuid TEXT NOT NULL`, `updatedAt INTEGER NOT NULL`, `deletedAt INTEGER` to `addresses` and `ride_templates` (backfill UUIDs; add unique index on `uuid`).
   * Update DAOs so normal UI queries filter `WHERE deletedAt IS NULL`, and deletes set `deletedAt = now, updatedAt = now` instead of hard `DELETE`.
2. **Pairing Token & 1-Button Pairing in `SettingsManager` / `TdaWebServerService`:**
   * Add `syncToken: String` (generate a random 16–32 char hex/base32 token on first use).
   * Add a **"Pair Office PC"** button that opens a 60-second single-use pairing window for `POST /api/v1/pair` (with optional UDP port `8081` `"TDA-DISCOVER-V1"` responder so `tda-office` also finds the phone's IP automatically).
   * Keep the device's LAN IP + token viewable (with a *"Regenerate Token"* button) as a manual fallback.
3. **Ktor Routes in `TdaWebServerService`:**
   * Install `ContentNegotiation` with `gson()` (already in `app/build.gradle.kts`).
   * Add `GET /api/v1/ping`, `POST /api/v1/pair`, `GET /api/v1/profile`, `GET /api/v1/shifts`, and `POST /api/v1/sync/directory` with Bearer token validation on protected endpoints.

### 5.2 PC Companion (`tda-office`) Checklist
1. **Local SQLite (`~/.local/share/tda-office/tda_office.db`):**
   * Single unified schema storing `shifts` (with `status`: `IMPORTED` / `REVIEWED` / `FINALIZED`, plus `raw_json` backup), `shift_events`, `addresses`, `ride_templates`, `profile_cache`, and `sync_state`.
2. **Sync Client:**
   * Pure Python stdlib (`urllib.request` + `json`), configurable host/port + Bearer token stored in `~/.config/tda-office/config.json`.
   * Pre-sync automatic DB backup snapshot.
3. **Packaging & Distribution (`appima` compatible):**
   * Python 3 + PySide6 (Qt 6) native KDE Plasma 6 / Wayland app.
   * Built via PyInstaller + `appimagetool` as `tda-office-<version>-x86_64.AppImage` + `SHA256SUMS` on GitHub Releases (`v*` tags), with top-level `tda-office.desktop` and scalable SVG icon.

---

## 6. Paperwork & Report Design Notes (For Rework on PC)

Observations gathered from `vorlage-bericht.ods` and `TdaReportFormatter.kt` to address when designing the finalized **Shift Report** and **Monthly Report** in `tda-office`:

1. **Taximeter Occupied Kilometers (`Besetzt`):** `ShiftEntity` already captures `clockCounterUsedStart` and `clockCounterUsedEnd` (currently left blank in `TdaReportFormatter.kt`). For now, `tda-office` simply documents this official fare-device counter alongside the other counters; an efficiency metric (e.g. total shift revenue per overall km) can remain an optional sidenote for later.
2. **Working Hours (`Lohnstunden`) vs. Readiness (`Bereitschaft`):**
   * `vorlage-bericht.ods` shows `Schicht 9,00 h`, `Pause 1,25 h`, `Bereitschaft 2,25 h`, and `Lohnstunden 5,50 h` (`9.0 - 1.25 - 2.25`), whereas `TDAShiftCalculator` currently calculates `netWorkingTime = total - break`.
   * In `tda-office`, make the `Lohnstunden` rule explicit (and configurable if needed) so shift and monthly hour totals match your real payroll rules.
3. **Payment Categories (`Cash` / `FixedPrice` / `Invoice`) & Deposits (`Anzahlung`):**
   * `vorlage-bericht.ods` splits revenue into two columns (`Rechnung` and `Bar`), while `TDArideData` has three `typePayment` values (`Cash`, `FixedPrice`, `Invoice`) plus `deposit`.
   * Clarify on the PC side whether `FixedPrice` rides can be paid in cash or invoice (or get their own column/flag in reports) and how `deposit` should appear on the *Schichtabrechnung*.
4. **Automatic Counter Sanity Checks (PC Review UX):**
   * Flag discrepancies between `ridesCounterEnd - ridesCounterStart` vs. logged `TAXI` events, `priceCounterEnd - priceCounterStart` vs. sum of `clockPrice`, and `vehicleCounter` vs. `clockCounter` so missing rides or typos are caught before generating the final report.
