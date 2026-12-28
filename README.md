# TDA-Office

Native Linux (KDE Plasma 6 / Wayland, Python 3 + Qt 6) PC Office Companion for **TD-Assist** (Android).

Designed for taxi and private-hire drivers to manage shared contacts, ride templates, pre-orders, shift corrections, and printable A4 reports comfortably on a desktop PC, syncing directly with **TD-Assist** over local home/office Wi-Fi without any cloud service.

## Features (v0.7.0)

* **Multi-User Roles (Admin & Driver):**
  * **Admin (Superuser):** Manages Employees, Driver logins, Allowed TD-Assist Devices (with 1-button Wi-Fi LAN discovery & single-use pairing), Office Settings (including custom PDF viewer & default PDF output folder), and SQLite Backups under **Administration**.
  * **Driver:** Sees their own shifts, reports, and driver-scoped pre-orders, plus shared Contacts & Ride Templates, with a live device connection indicator in the toolbar.
  * **Top-Right Account Menu:** Live English / German language switching, self-service password change, and Log Out / Switch User.
* **Two-Way Local Wi-Fi Sync (`SYNC-CONTRACT.md` v1):**
  * Syncs shared Contacts (`addresses`), Ride Templates (`ride_templates`), driver-scoped Pre-Orders (`pre_orders`), and one-way Shift exports (`shifts` + `shift_events` + `waitStops`) directly with TD-Assist's embedded Ktor server.
  * Automatic pre-sync SQLite hot backups with rotation; PC-reviewed/finalized/disqualified shifts are never overwritten by future phone syncs.
* **Pre-Orders & Schedule PDF:**
  * Create, filter, and manage upcoming pre-orders with explicit (non-prefilled) Date & Time validation, a 24-hour analog Pixel-style clock time picker, multi-word umlaut-tolerant contact/address search, and Ride Template autofill.
  * Export clean A4 printable Pre-Orders schedules to PDF.
* **Shifts Review, Editing & A4 Shift Report PDF (*Schichtabrechnung*):**
  * Automatic counter & revenue plausibility checks, Invoice fare handling (`paidPrice = 0.0`, co-pays tracked separately as `deposit`), human-readable durations (`Std. / Min.` / `h / min`).
  * Full editing of shift counters, events, and explicit **Waittime Stops (`waitStops`)** (start/end time, duration, location), **Split Shift** (with midpoint counter division for forgotten end-shifts), Disqualify with mandatory reason, Reset to Raw phone snapshot, and `isSent` lock.
  * Paginated A4 **Shift Report PDF** with repeated headers (`Seite k / N`), vehicle/taximeter counters, ride distances, waittime stops, and pinned page/grand totals.
* **Driver Efficiency Dashboard:**
  * Interactive native Qt 6 KPI cards & charts across up to the last **20** non-disqualified shifts: `€/km` & `€/Work Hour` trend lines, Invoice vs. Cash sales volume & vehicle km bars, and Work Hours vs. Readiness bars with live hover tooltips (driver-scoped, with a driver selector for Admin).
* **XDG-Compliant & Immutable-OS Safe:**
  * SQLite DB & backups: `~/.local/share/tda-office/`
  * App config: `~/.config/tda-office/config.json` (permissions `0600`)
* **AppImage Packaging for `appima`:**
  * Builds self-contained `dist/tda-office-<version>-x86_64.AppImage` + `dist/SHA256SUMS` locally on Linux.

## Running from Source

Requires Python 3.11+ and `PySide6-Essentials` (or system `python-pyside6` on Arch Linux).

```bash
python3 -m tda_office
```

Headless CLI sync option:

```bash
python3 -m tda_office --sync
```

## Running Tests

```bash
QT_QPA_PLATFORM=offscreen python3 -W default -m unittest discover -s tests -v
```

## Building the AppImage Locally (for `appima`)

```bash
python3 -m venv .venv-build
.venv-build/bin/pip install PySide6-Essentials pyinstaller
PYTHON_BIN=.venv-build/bin/python bash packaging/build_appimage.sh
```

To publish a release for automatic updates via [`appima`](https://github.com/hagdervriese/appima):

1. Tag and push the release version (e.g. `v0.7.0`).
2. Create a GitHub Release for that tag and attach `dist/tda-office-<version>-x86_64.AppImage` and `dist/SHA256SUMS`.
3. `appima` will automatically detect new versions, verify SHA-256, extract the SVG icon, and update in place.

## Sync Specification

See [`SYNC-CONTRACT.md`](SYNC-CONTRACT.md) for the shared HTTP+JSON API and database rules implemented by both **TD-Assist** (Android) and **TDA-Office** (PC).

## License

GNU General Public License v3.0 — see [`LICENSE`](LICENSE).
