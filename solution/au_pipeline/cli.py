"""Command line interface.

    python -m au_pipeline [--db PATH] [--schemas DIR] ingest <drop-or-folder>...
    python -m au_pipeline [--db PATH] [--schemas DIR] report --out <dir>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import pii
from .db import connect
from .ingest import expand_drops, ingest_drop
from .report import write_reports
from .schema import DEFAULT_SCHEMAS_DIR, load_catalogue

DB_ENV = "AU_DB"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="au_pipeline", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=os.environ.get(DB_ENV, "au_ledger.db"),
                   help=f"SQLite database file (default: ${DB_ENV} or au_ledger.db)")
    p.add_argument("--schemas", default=str(DEFAULT_SCHEMAS_DIR),
                   help="directory holding workflow schemas and dispositions.csv")
    sub = p.add_subparsers(dest="command", required=True)
    ing = sub.add_parser("ingest", help="ingest one or more drops (or folders of drops)")
    ing.add_argument("paths", nargs="+", type=Path)
    rep = sub.add_parser("report", help="write the five report files")
    rep.add_argument("--out", required=True, type=Path)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    catalogue = load_catalogue(args.schemas)
    key = pii.get_key()
    conn = connect(args.db, key)
    try:
        if args.command == "ingest":
            drops = expand_drops(args.paths)
            if not drops:
                print("error: no drops found (a drop contains leads/ or events/)", file=sys.stderr)
                return 2
            for drop in drops:
                ingest_drop(conn, catalogue, drop, key)
        else:
            quality = write_reports(conn, catalogue, args.out)
            print(f"reports written to {args.out}")
            print(json.dumps(quality, indent=2))
    finally:
        conn.close()
    return 0
