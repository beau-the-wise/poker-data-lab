"""Command line entry point.

    python -m pokerlab ingest PATH [PATH ...]   copy hand-history files/folders into the vault, then build
    python -m pokerlab build                    rebuild the database from the vault
    python -m pokerlab report                   write the summary report and CSV exports
    python -m pokerlab all PATH [PATH ...]      ingest + build + report

Add --data-dir DIR to keep the data somewhere other than ./data next to this project.
This tool makes no network connections.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from .report import build_report
from .storage import build_database, data_paths, import_files

DEFAULT_DATA = Path(__file__).resolve().parent.parent / "data"


def main() -> None:
    ap = argparse.ArgumentParser(prog="pokerlab", description="Local, offline poker hand-history lab")
    ap.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("ingest", "all"):
        sp = sub.add_parser(name)
        sp.add_argument("paths", nargs="+", type=Path, help="hand-history .txt files or folders")
    sub.add_parser("build")
    sub.add_parser("report")
    args = ap.parse_args()
    data_dir = args.data_dir.resolve()

    if args.cmd in ("ingest", "all"):
        for line in import_files(args.paths, data_dir):
            print(line)
    if args.cmd in ("ingest", "build", "all"):
        c = build_database(data_dir)
        print(f"database built: {c['hands']:,} hands from {c['files']} files; "
              f"{c['skipped']} skipped (errors), {c['duplicates']} duplicates, {c['issues']} issues logged")
        print(f"  -> {data_paths(data_dir)['db']}")
    if args.cmd in ("report", "all"):
        path = build_report(data_dir)
        print(f"report written: {path}")
        print(f"exports in:     {data_paths(data_dir)['exports']}")
