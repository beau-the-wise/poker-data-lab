"""Tournament hands and results (WPN / ACR), kept completely apart from the cash-game data.

    python -m pokerlab tourney PATH [PATH ...]    import tournament files from folders/files, build, export

Inputs
  * hand histories: "HH<date> SCHEDULEDID-G<tournament>T<table> TN-<name> ...txt" (also SITGOID / CYCLONESID)
  * results summaries: "TS<date> T<tournament> E<entry> <game> $<buy-in> + $<fee>.ots" (JSON written by ACR)

How hands are parsed
  A tournament hand differs from a cash hand in a few fixed ways: "Game Hand #.. - Tournament #.. - Level N
  (sb/bb)" header, chip amounts without "$", and pot lines without "| Rake". Each line is rewritten into the
  cash shape (header rebuilt, "$" put in front of chip amounts, "| Rake $0.00" added) and then parsed by the
  SAME parser and money check as cash hands. So "dollars" in the tables below are tournament CHIPS, and the
  *_bb columns are big blinds at that level. Anything that still doesn't match is logged in parse_issues.

Privacy
  Summaries list every player's finish. Only hero's row is stored. Hero is recognised by the "Dealt to" name
  in the tournament hand histories; no screen names are written to the database.

Where it lives: data/tourney/ (raw/ vault + manifest, tourney.sqlite, exports/). Rebuilt from raw/ every time.
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Iterable, List, Optional

from .features import build_rows
from .parser_wpn import Issue, parse_hand, split_hands
from .storage import SCHEMA as CASH_SCHEMA, _insert, import_files

HH_NAME = re.compile(r"(SCHEDULEDID|SITGOID|CYCLONESID)-G(\d+)T(\d+) TN-(.+?) GAMETYPE-")
TS_NAME = re.compile(r"^TS\d{8} T(\d+) E(\d+) (.+?) \$([\d.,]+) \+ \$([\d.,]+)\.ots$")
T_HEADER = re.compile(
    r"^Game Hand #(?P<id>\d+) - Tournament #(?P<tid>\d+) - (?P<game>.+?) ?\((?P<limit>No Limit|Pot Limit|Fixed Limit)\)"
    r" - Level (?P<lvl>\d+) \((?P<sb>[\d.,]+)/(?P<bb>[\d.,]+)\)\s*- (?P<dt>\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) UTC$")
CHIPS = re.compile(r"(?<![\w$.#/'])(\d[\d,]*\.\d+)(?![\d.])")
POT_NO_RAKE = re.compile(r"^((?:Main pot|Side pot\(\d+\)) \$[\d.,]+)$")
ANTE = re.compile(r" posts ante \$([\d.,]+)$")

TOURNEY_SCHEMA = """
CREATE TABLE tourney_hands (
    hand_id TEXT PRIMARY KEY, tournament_id TEXT, table_no TEXT, level INTEGER, ante REAL
);
CREATE TABLE tournaments (
    -- entry_id: 1, 2, ... for re-entries; the tournament's hands are counted on entry 1
    tournament_id TEXT, entry_id TEXT, kind TEXT, name TEXT, game TEXT,
    buy_in REAL, fee REAL, start_utc TEXT, end_utc TEXT, players INTEGER, prize_pool REAL,
    finish INTEGER, prize REAL, ticket_value REAL, net REAL, hands INTEGER,
    PRIMARY KEY (tournament_id, entry_id)
);
"""


def paths(data_dir: Path) -> dict:
    root = data_dir / "tourney"
    return {"root": root, "raw": root / "raw", "manifest": root / "raw" / "manifest.json",
            "db": root / "tourney.sqlite", "exports": root / "exports"}


def find_files(sources: Iterable[Path]) -> List[Path]:
    out: List[Path] = []
    for src in sources:
        src = Path(src)
        cands = [src] if src.is_file() else (list(src.rglob("*.txt")) + list(src.rglob("*.ots")) if src.is_dir() else [])
        out += [f for f in cands if HH_NAME.search(f.name) or TS_NAME.match(f.name)]
    return sorted(out)


def import_tourney(sources: Iterable[Path], data_dir: Path) -> List[str]:
    """Copy tournament files into data/tourney/raw (read-only, fingerprinted, same vault rules as cash)."""
    return import_files(find_files(sources), paths(data_dir)["root"])


# ------------------------------------------------------------------ hands

def to_cash_shape(block):
    """Rewrite one tournament hand into cash-hand lines. Returns (block, tournament_id, level) or None."""
    first_no, first = block[0]
    m = T_HEADER.match(first)
    if not m:
        return None
    header = (f"Hand #{m['id']} - {m['game']} ({m['limit']}) - ${m['sb']}/${m['bb']} - {m['dt']} UTC")
    out = [(first_no, header)]
    for no, text in block[1:]:
        t = CHIPS.sub(r"$\1", text)
        t = POT_NO_RAKE.sub(r"\1 | Rake $0.00", t)
        out.append((no, t))
    return out, m["tid"], int(m["lvl"])


def _hand_blocks(lines: List[str]):
    """split_hands() cuts at 'Hand #'; tournament hands start with 'Game Hand #', so cut there instead."""
    shifted = [("Hand #" + l[len("Game Hand #"):]) if l.startswith("Game Hand #") else l for l in lines]
    for start, block in split_hands(shifted):
        yield [(no, ("Game " + t) if t.startswith("Hand #") else t) for no, t in block]


# ------------------------------------------------------------------ build

def build(data_dir: Path) -> dict:
    p = paths(data_dir)
    manifest = json.loads(p["manifest"].read_text(encoding="utf-8")) if p["manifest"].exists() else []
    if not manifest:
        raise SystemExit("No tournament files imported yet. Run: python -m pokerlab tourney <folder>")
    tmp = p["db"].with_suffix(".building")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    cur = con.cursor()
    cur.executescript(CASH_SCHEMA + TOURNEY_SCHEMA)

    counts = {"files": 0, "hands": 0, "skipped": 0, "duplicates": 0, "issues": 0, "tournaments": 0}
    seen, hero_names, hands_per_t = set(), set(), {}
    summaries = []
    for file_id, m in enumerate(manifest, start=1):
        path = p["raw"] / m["stored_name"]
        if m["original_name"].endswith(".ots"):
            summaries.append((m["original_name"], path))
            continue
        hm = HH_NAME.search(m["original_name"])
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        h_rows, p_rows, a_rows, r_rows, t_rows, issues = [], [], [], [], [], []
        for block in _hand_blocks(lines):
            shaped = to_cash_shape(block)
            if shaped is None:
                issues.append(Issue("error", "bad_header", "Not a recognised tournament hand header; block skipped",
                                    block[0][0], block[0][1][:120]))
                counts["skipped"] += 1
                continue
            sblock, tid, lvl = shaped
            hand, hand_issues = parse_hand(sblock, m["original_name"])
            issues.extend(hand_issues)
            if hand is None or any(i.severity == "error" for i in hand_issues):
                counts["skipped"] += 1
                continue
            if hand.hand_id in seen:
                counts["duplicates"] += 1
                continue
            seen.add(hand.hand_id)
            hero_names.add(hand.hero_name)
            hand_row, players, acts, result, extra = build_rows(hand, file_id)
            issues.extend(extra)
            warnings = [i for i in hand_issues + extra if i.severity == "warning"]
            hand_row["n_warnings"] = len(warnings)
            hand_row["analysis_ok"] = int(not warnings)
            antes = [a.amount for a in hand.actions if a.kind == "post_ante"]
            h_rows.append(hand_row); p_rows += players; a_rows += acts; r_rows.append(result)
            t_rows.append({"hand_id": hand.hand_id, "tournament_id": tid, "table_no": hm.group(3) if hm else None,
                           "level": lvl, "ante": max(antes) / 100 if antes else 0.0})
            hands_per_t[tid] = hands_per_t.get(tid, 0) + 1
        for table, rows in (("hands", h_rows), ("hand_players", p_rows), ("actions", a_rows),
                            ("hand_results", r_rows), ("tourney_hands", t_rows)):
            _insert(cur, table, rows)
        _insert(cur, "parse_issues", [{"file_id": file_id, "hand_id": i.hand_id, "line_no": i.line_no,
                                       "severity": i.severity, "code": i.code, "message": i.message,
                                       "line_redacted": i.line_redacted} for i in issues])
        cur.execute("INSERT INTO source_files VALUES (?,?,?,?,?,?,?)",
                    (file_id, m["original_name"], m["stored_name"], m["sha256"], m["bytes"], m["imported_at"], len(h_rows)))
        counts["files"] += 1; counts["hands"] += len(h_rows); counts["issues"] += len(issues)

    # results summaries: hero's rows only.
    # ACR writes a summary each time hero busts an entry; the LATEST one lists all of hero's entries with final
    # places (earlier ones show places from before late registration closed). So: one summary per tournament,
    # one row per entry in it, each entry costing one buy-in + fee.
    by_t: dict = {}
    for name, path in summaries:
        sm = TS_NAME.match(name)
        j = json.loads(path.read_text(encoding="utf-8-sig"))
        tid = j["tournament_number"].lstrip("T#")
        by_t.setdefault(tid, []).append((j.get("player_count") or 0, j.get("end_date_utc") or "", sm, j))
    for tid, files in by_t.items():
        _pc, _end, sm, j = max(files, key=lambda x: (x[0], x[1]))
        mine = [r for r in j.get("tournament_finishes_and_winnings", []) if r.get("player_name") in hero_names]
        if not mine:
            continue
        mine += [{}] * (len(files) - len(mine))        # an entry with a summary file but no row in the final list
        buy_in, fee = float(sm.group(4).replace(",", "")), float(sm.group(5).replace(",", ""))
        for entry_no, r in enumerate(sorted(mine, key=lambda r: r.get("finish_position") or 10**9), start=1):
            prize, ticket = float(r.get("prize") or 0), float(r.get("ticket_value") or 0)
            cur.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (tid, str(entry_no), None, None, sm.group(3), buy_in, fee, j.get("start_date_utc"),
                         j.get("end_date_utc"), j.get("player_count"), j.get("prize_pool"), r.get("finish_position"),
                         prize, ticket, round(prize + ticket - buy_in - fee, 2),
                         hands_per_t.get(tid, 0) if entry_no == 1 else 0))
    # tournament name and kind come from the hand-history file names
    for (orig,) in cur.execute("SELECT original_name FROM source_files").fetchall():
        hm = HH_NAME.search(orig)
        if hm:
            con.execute("UPDATE tournaments SET name = ?, kind = ? WHERE tournament_id = ? AND name IS NULL",
                        (hm.group(4), hm.group(1).replace("ID", "").lower(), hm.group(2)))
    counts["tournaments"] = cur.execute("SELECT COUNT(*) FROM tournaments").fetchone()[0]
    con.commit()
    con.close()
    if p["db"].exists():
        p["db"].unlink()
    tmp.rename(p["db"])
    export(data_dir)
    return counts


def export(data_dir: Path) -> None:
    p = paths(data_dir)
    p["exports"].mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p["db"])
    queries = {
        "tournaments": "SELECT * FROM tournaments ORDER BY start_utc",
        "hands": "SELECT h.*, t.tournament_id, t.level, t.ante FROM hands h JOIN tourney_hands t USING (hand_id) "
                 "ORDER BY h.played_at_utc",
        "hand_results": "SELECT * FROM hand_results ORDER BY hand_id",
        "actions": "SELECT * FROM actions ORDER BY hand_id, seq",
        "hand_players": "SELECT * FROM hand_players ORDER BY hand_id, seat",
        "parse_issues": "SELECT * FROM parse_issues ORDER BY issue_id",
    }
    for name, sql in queries.items():
        c = con.execute(sql)
        with open(p["exports"] / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([d[0] for d in c.description])
            w.writerows(c)
    con.close()


def summary_lines(data_dir: Path) -> List[str]:
    con = sqlite3.connect(paths(data_dir)["db"])
    n, cost, won, cashes = con.execute(
        "SELECT COUNT(*), SUM(buy_in + fee), SUM(prize + ticket_value), SUM(prize + ticket_value > 0) FROM tournaments").fetchone()
    con.close()
    if not n:
        return ["no tournament results yet"]
    roi = 100 * (won - cost) / cost if cost else float("nan")
    lines = [f"tournaments (summaries): {n} entries · buy-ins ${cost:,.2f} · prizes ${won:,.2f} · net ${won - cost:+,.2f} · "
             f"ROI {roi:+.0f}% · {cashes} cashes"]
    for label, value in ledger_tournament_totals(data_dir).items():
        lines.append(f"  {label}: {value}")
    return lines


TOURNEY_CATEGORIES = ("Scheduled Tournament", "SitGo Tournament", "OnDemand Tournament", "Cyclones", "Double or Nothing")
PROMO_CATEGORIES = ("Promotions", "Bonuses")


def ledger_tournament_totals(data_dir: Path) -> dict:
    """Cross-check from the cashier ledger (data/ledger/ledger.sqlite, if present): tournament money in/out and
    promotions such as the Daily Double reward, which no hand history or summary file contains."""
    db = data_dir / "ledger" / "ledger.sqlite"
    if not db.exists():
        return {}
    con = sqlite3.connect(db)
    q = ",".join("?" * len(TOURNEY_CATEGORIES))
    t_in, t_out = con.execute(f"SELECT COALESCE(SUM(money_in),0), COALESCE(SUM(money_out),0) FROM cashier_tx "
                              f"WHERE category IN ({q})", TOURNEY_CATEGORIES).fetchone()
    q = ",".join("?" * len(PROMO_CATEGORIES))
    promos = con.execute(f"SELECT occurred_local, method, money_in FROM cashier_tx WHERE category IN ({q}) "
                         f"ORDER BY occurred_local", PROMO_CATEGORIES).fetchall()
    con.close()
    promo_total = sum(p[2] for p in promos)
    out = {"cashier, all tournament types": f"paid in ${t_out:,.2f} · paid out ${t_in:,.2f} · net ${t_in - t_out:+,.2f}",
           "cashier promotions/bonuses": f"${promo_total:,.2f}" + "".join(f" · {d[:10]} {m} ${v:,.2f}" for d, m, v in promos),
           "cashier net incl. promotions": f"${t_in - t_out + promo_total:+,.2f}"}
    return out
