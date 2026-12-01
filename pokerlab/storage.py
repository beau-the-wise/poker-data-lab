"""Local storage: the raw-file vault and the SQLite database.

Raw vault (data/raw/)
  Every imported file is COPIED here, named by its SHA-256 fingerprint, and
  marked read-only. Your original files are only ever read, never moved or
  edited. Importing the same file twice is a no-op (same fingerprint).

Database (data/lab.sqlite)
  Always rebuilt from the vault, so it is disposable: delete it and run
  `build` to get exactly the same result. That makes parser fixes easy - fix
  the code, rebuild, done.

Privacy
  No screen names are written to the database. Hero is 'HERO'; every
  opponent is 'OPP' and is identified only by seat/position inside a single
  hand. There is deliberately no stable opponent ID, so the data cannot be
  used to build profiles of individual opponents.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List

from .features import build_rows
from .parser_wpn import Issue, parse_file
from . import stackchain, tabling

SCHEMA = """
CREATE TABLE source_files (
    file_id        INTEGER PRIMARY KEY,
    original_name  TEXT NOT NULL,
    stored_name    TEXT NOT NULL,
    sha256         TEXT NOT NULL UNIQUE,
    bytes          INTEGER NOT NULL,
    imported_at    TEXT NOT NULL,
    n_hands_parsed INTEGER
);
CREATE TABLE hands (
    hand_id TEXT PRIMARY KEY, file_id INTEGER, start_line INTEGER, played_at_utc TEXT,
    table_name TEXT, game TEXT, game_raw TEXT, stakes TEXT, sb REAL, bb REAL, ante REAL,
    max_seats INTEGER, n_dealt INTEGER, is_bomb_pot INTEGER, is_run_it_twice INTEGER,
    hero_seat INTEGER, hero_position TEXT, hero_start_stack_bb REAL,
    hero_cards TEXT, hero_hand_class TEXT,
    flop TEXT, turn TEXT, river TEXT, board2 TEXT, final_street TEXT,
    hero_vpip INTEGER, hero_pfr INTEGER, hero_3bet_opp INTEGER, hero_3bet INTEGER,
    hero_saw_flop INTEGER, hero_saw_turn INTEGER, hero_saw_river INTEGER,
    hero_was_pf_aggressor INTEGER,
    n_warnings INTEGER, analysis_ok INTEGER,
    table_key TEXT, tables_open INTEGER      -- multi-tabling: see pokerlab/tabling.py
);
CREATE TABLE stack_chain (
    hand_id TEXT PRIMARY KEY, prev_hand_id TEXT, table_key TEXT,
    expected REAL, actual REAL, diff REAL, status TEXT          -- see pokerlab/stackchain.py
);
CREATE TABLE table_stints (
    stint_id INTEGER PRIMARY KEY, table_key TEXT, start_utc TEXT, end_utc TEXT,
    n_hands INTEGER, seconds INTEGER
);
CREATE TABLE hand_players (
    hand_id TEXT, seat INTEGER, player TEXT, position TEXT,
    start_stack REAL, start_stack_bb REAL, shown_cards TEXT,
    PRIMARY KEY (hand_id, seat)
);
CREATE TABLE actions (
    hand_id TEXT, seq INTEGER, street TEXT, seat INTEGER, position TEXT, is_hero INTEGER,
    action TEXT, is_voluntary INTEGER, amount REAL, amount_bb REAL,
    to_amount REAL, to_amount_bb REAL, is_all_in INTEGER,
    pot_before REAL, pot_before_bb REAL, to_call REAL, to_call_bb REAL,
    stack_before_bb REAL, eff_stack_bb REAL, n_active_before INTEGER,
    raises_before INTEGER, facing TEXT, size_pct_pot REAL,
    PRIMARY KEY (hand_id, seq)
);
CREATE TABLE hand_results (
    hand_id TEXT PRIMARY KEY, hero_invested REAL, hero_collected REAL, hero_cashout REAL,
    hero_net REAL, hero_net_bb REAL, hero_went_to_showdown INTEGER, hero_won_at_showdown INTEGER,
    total_pot REAL, rake REAL, jp_fee REAL, accounting_ok INTEGER, accounting_diff REAL
);
CREATE TABLE parse_issues (
    issue_id INTEGER PRIMARY KEY, file_id INTEGER, hand_id TEXT, line_no INTEGER,
    severity TEXT, code TEXT, message TEXT, line_redacted TEXT
);
CREATE INDEX ix_actions_hero ON actions(is_hero, street);
CREATE INDEX ix_hands_scope ON hands(game, analysis_ok, is_bomb_pot);
"""


def data_paths(data_dir: Path) -> dict:
    return {
        "root": data_dir,
        "raw": data_dir / "raw",
        "manifest": data_dir / "raw" / "manifest.json",
        "db": data_dir / "lab.sqlite",
        "exports": data_dir / "exports",
        "reports": data_dir / "reports",
    }


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_manifest(p: dict) -> List[dict]:
    if p["manifest"].exists():
        return json.loads(p["manifest"].read_text(encoding="utf-8"))
    return []


def _save_manifest(p: dict, manifest: List[dict]) -> None:
    """Write the manifest atomically: a crash mid-write can never leave a truncated file."""
    tmp = p["manifest"].with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(tmp, p["manifest"])


def import_files(sources: Iterable[Path], data_dir: Path) -> List[str]:
    """Copy hand-history files into the vault. Returns human-readable log lines.

    Crash-safe: the manifest is saved after every file, and a copy left behind by an interrupted
    run is reused if its fingerprint checks out (or replaced if it was cut short)."""
    p = data_paths(data_dir)
    p["raw"].mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(p)
    known = {m["sha256"] for m in manifest}
    log = []
    files: List[Path] = []
    for src in sources:
        src = Path(src)
        if src.is_dir():
            files.extend(sorted(x for x in src.rglob("*.txt") if x.is_file()))
        elif src.is_file():
            files.append(src)
        else:
            log.append(f"not found, skipped: {src}")
    for f in files:
        digest = sha256_of(f)
        if digest in known:
            log.append(f"already imported: {f.name}")
            continue
        stored = f"{digest[:16]}__{f.name}"
        dest = p["raw"] / stored
        if dest.exists() and sha256_of(dest) == digest:
            log.append(f"recovered copy from an interrupted run: {f.name}")
        else:
            if dest.exists():                        # partial copy from an interrupted run
                os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
                dest.unlink()
            shutil.copy2(f, dest)                   # read the original, write a copy
            os.chmod(dest, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)   # copy is read-only
            if sha256_of(dest) != digest:
                raise RuntimeError(f"copy verification failed for {f}")
        manifest.append({
            "original_name": f.name,
            "stored_name": stored,
            "sha256": digest,
            "bytes": f.stat().st_size,
            "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        known.add(digest)
        _save_manifest(p, manifest)                 # after every file, not just at the end
        log.append(f"imported: {f.name}")
    return log


def _insert(cur: sqlite3.Cursor, table: str, rows: List[dict]) -> None:
    if not rows:
        return
    cols = list(rows[0].keys())
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
    cur.executemany(sql, [tuple(r[c] for c in cols) for r in rows])


def _add_tabling(cur: sqlite3.Cursor, blitz_entry: dict) -> None:
    """Fill hands.table_key / hands.tables_open and the table_stints table (see tabling.py)."""
    rows = cur.execute("SELECT hand_id, played_at_utc, table_name FROM hands").fetchall()
    if not rows:
        return
    keyed = [(hid, at, tabling.table_key(name or "", blitz_entry.get(hid))) for hid, at, name in rows]
    stints, open_at = tabling.build_stints(keyed)
    cur.executemany("UPDATE hands SET table_key = ?, tables_open = ? WHERE hand_id = ?",
                    [(key, open_at[hid], hid) for hid, _at, key in keyed])
    _insert(cur, "table_stints", stints)


def build_database(data_dir: Path) -> dict:
    """(Re)build data/lab.sqlite from every file in the vault. Returns counts."""
    p = data_paths(data_dir)
    manifest = _load_manifest(p)
    if not manifest:
        raise SystemExit("Nothing imported yet. Run: python -m pokerlab ingest <file-or-folder>")
    tmp = p["db"].with_suffix(".building")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    cur = con.cursor()
    cur.executescript(SCHEMA)

    seen_ids = set()
    blitz_entry = {}                                 # hand_id -> Blitz entry number from a RUSHID file name
    counts = {"files": 0, "hands": 0, "skipped": 0, "duplicates": 0, "issues": 0}
    for file_id, m in enumerate(manifest, start=1):
        path = p["raw"] / m["stored_name"]
        hands, issues = parse_file(str(path), m["original_name"])
        entry = tabling.blitz_entry_from_filename(m["original_name"])
        if entry:                                    # remember it even when the hand itself is a duplicate
            for hand in hands:
                blitz_entry.setdefault(hand.hand_id, entry)
        issues_by_hand = {}
        for iss in issues:
            if iss.hand_id:
                issues_by_hand.setdefault(iss.hand_id, []).append(iss)
        counts["skipped"] += len({i.hand_id or f"line{i.line_no}" for i in issues if i.severity == "error"})
        h_rows, p_rows, a_rows, r_rows = [], [], [], []
        for hand in hands:
            if hand.hand_id in seen_ids:
                issues.append(Issue("info", "duplicate_hand", "Hand already loaded from an earlier file; skipped",
                                    hand.start_line, None, hand.hand_id))
                counts["duplicates"] += 1
                continue
            seen_ids.add(hand.hand_id)
            hand_row, players, acts, result, extra = build_rows(hand, file_id)
            issues.extend(extra)
            warnings = [i for i in issues_by_hand.get(hand.hand_id, []) + extra if i.severity == "warning"]
            hand_row["n_warnings"] = len(warnings)
            hand_row["analysis_ok"] = int(not warnings)
            h_rows.append(hand_row)
            p_rows.extend(players)
            a_rows.extend(acts)
            r_rows.append(result)
        _insert(cur, "hands", h_rows)
        _insert(cur, "hand_players", p_rows)
        _insert(cur, "actions", a_rows)
        _insert(cur, "hand_results", r_rows)
        _insert(cur, "parse_issues", [{
            "file_id": file_id, "hand_id": i.hand_id, "line_no": i.line_no, "severity": i.severity,
            "code": i.code, "message": i.message, "line_redacted": i.line_redacted} for i in issues])
        cur.execute("INSERT INTO source_files VALUES (?,?,?,?,?,?,?)",
                    (file_id, m["original_name"], m["stored_name"], m["sha256"], m["bytes"],
                     m["imported_at"], len(h_rows)))
        counts["files"] += 1
        counts["hands"] += len(h_rows)
        counts["issues"] += len(issues)
    _add_tabling(cur, blitz_entry)
    _insert(cur, "stack_chain", stackchain.check(cur))       # needs table_key from _add_tabling
    con.commit()
    con.close()
    replace_db(tmp, p["db"])
    return counts


def replace_db(tmp: Path, db: Path) -> None:
    """Swap a freshly built database in for the old one.

    Normally a plain atomic rename. On Windows that fails while anything else has the old file open (a Jupyter
    kernel, a DB browser), so the fallback copies the new contents into the existing file with SQLite's backup API,
    which works while other connections are open, as long as none of them is mid-write.
    """
    try:
        os.replace(tmp, db)
        return
    except PermissionError:
        pass
    src, dst = sqlite3.connect(tmp), sqlite3.connect(db, timeout=30)
    try:
        src.backup(dst)
    except sqlite3.OperationalError as e:
        raise RuntimeError(f"{db.name} is busy in another program ({e}). Close Jupyter or any database viewer "
                           f"and run this again. The new build is kept at {tmp}.") from e
    finally:
        src.close(); dst.close()
    tmp.unlink()
