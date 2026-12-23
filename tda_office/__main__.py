"""CLI / GUI entry point for TDA-Office."""

from __future__ import annotations

import argparse
import sys

from tda_office import __app_name__, __version__
from tda_office.core.config import load_config
from tda_office.core.database import TdaDatabase
from tda_office.core.models import SyncError
from tda_office.core.sync_client import TdaSyncClient


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tda-office",
        description="PC Office Companion for TD-Assist (Contacts, Ride Templates & Reports).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{__app_name__} {__version__}",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Run a headless two-way Contacts & Ride Templates sync and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.sync:
        cfg = load_config()
        db = TdaDatabase()
        client = TdaSyncClient(cfg)
        try:
            res = client.sync_directory(db)
        except SyncError as exc:
            print(f"Sync failed: {exc}", file=sys.stderr)
            return 1
        print(
            f"Sync OK: sent {res.addresses_sent} contacts / {res.templates_sent} templates; "
            f"applied {res.addresses_applied_locally} contacts / "
            f"{res.templates_applied_locally} templates."
        )
        return 0

    from tda_office.gui.app import run_gui

    return run_gui([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
