"""Multi-tabling detection: how many tables hero had going at once.

Everything here uses only what an ACR hand history actually contains:
  * the hand's START time (UTC, whole seconds) from the "Hand #..." header
  * the table name from the "<name> N-max Seat #X is the button" line
  * for Blitz only: the entry number in the per-entry file name (RUSHID-G...T<entry>)

Hand histories do NOT record when a hand ended, when hero sat down, or when hero left. So:

Table stint
  A run of hero's hands at one table with no gap longer than STINT_GAP_SECONDS between
  consecutive hands. Its interval is [first hand's start, last hand's start]. No completion
  time is assumed for the last hand, so the interval is a LOWER BOUND on the time hero was seated.

Tables open at a hand
  The number of stints whose interval contains that hand's start time (its own stint included).
  Two tables only count as simultaneous when hero was dealt in at one table between two hands
  hero was dealt at the other. Leaving table A and then opening table B is never counted as 2.

Table identity
  Regular tables: the table name (ACR table names are unique while a table is running).
  Blitz: every hand says "Blitz Poker", so the entry number from the file name is used. A Blitz
  hand only seen in an HM3 export has no entry number; those hands are grouped as one entry and
  the session is flagged "blitz_entry_unknown".

Standard library only, like the rest of pokerlab.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Tuple

STINT_GAP_SECONDS = 10 * 60      # same table, no hand for 10+ min -> hero sat out or left; new stint
BLITZ_UNKNOWN = "Blitz Poker#entry?"
BUCKETS = ("1", "2", "3", "4+")
CLASS_NAMES = {"1": "single-table", "2": "2-table", "3": "3-table", "4+": "4+ tables"}

_ENTRY_IN_FILENAME = re.compile(r"RUSHID-G(\d+)T(\d+)")


def blitz_entry_from_filename(name: str) -> Optional[str]:
    """'HH20240203 RUSHID-G31094947T760241800 TN-Blitz Poker ...txt' -> 'G31094947T760241800'."""
    m = _ENTRY_IN_FILENAME.search(name)
    return f"G{m.group(1)}T{m.group(2)}" if m else None


def is_blitz(table_name: str) -> bool:
    return table_name.startswith("Blitz")


def table_key(table_name: str, blitz_entry: Optional[str]) -> str:
    if not is_blitz(table_name):
        return table_name
    return f"{table_name}#{blitz_entry}" if blitz_entry else BLITZ_UNKNOWN


def bucket(n: int) -> str:
    return "4+" if n >= 4 else str(max(n, 1))


def _epoch(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ hand level

def build_stints(hands: Iterable[Tuple[str, str, str]]) -> Tuple[List[dict], Dict[str, int]]:
    """hands: (hand_id, played_at_utc ISO, table_key). Returns (stints, tables_open by hand_id).

    Each stint: stint_id, table_key, start_utc, end_utc, n_hands, seconds."""
    by_table: Dict[str, List[Tuple[int, str]]] = {}
    for hid, iso, key in hands:
        by_table.setdefault(key, []).append((_epoch(iso), hid))

    raw: List[Tuple[int, int, str, List[str]]] = []          # (start, end, key, hand_ids)
    for key, rows in by_table.items():
        rows.sort()
        cur = [rows[0]]
        for t, hid in rows[1:]:
            if t - cur[-1][0] > STINT_GAP_SECONDS:
                raw.append((cur[0][0], cur[-1][0], key, [h for _, h in cur]))
                cur = []
            cur.append((t, hid))
        raw.append((cur[0][0], cur[-1][0], key, [h for _, h in cur]))
    raw.sort()

    starts = sorted(s for s, _, _, _ in raw)
    ends = sorted(e for _, e, _, _ in raw)
    open_at: Dict[str, int] = {}
    stints = []
    for i, (s, e, key, hids) in enumerate(raw, start=1):
        stints.append({"stint_id": i, "table_key": key, "start_utc": _iso(s), "end_utc": _iso(e),
                       "n_hands": len(hids), "seconds": e - s})
    # tables open at time t = stints started at or before t minus stints that ended before t
    for rows in by_table.values():
        for t, hid in rows:
            open_at[hid] = bisect_right(starts, t) - bisect_left(ends, t)
    return stints, open_at


# --------------------------------------------------------------- session level

def session_profile(hand_times: List[str], hand_open: List[int], stints: List[dict],
                    blitz_unknown_hands: int = 0) -> dict:
    """Multi-tabling summary for one playing session.

    hand_times / hand_open: start time (ISO) and tables_open of every hero hand in the session.
    stints: the table stints that belong to the session."""
    n = len(hand_times)
    t0, t1 = _epoch(min(hand_times)), _epoch(max(hand_times))
    out: dict = {"hands": n, "start_utc": _iso(t0), "end_utc": _iso(t1), "max_tables": max(hand_open)}

    # share of hands at each table count (robust: needs no durations at all)
    hc = Counter(bucket(k) for k in hand_open)
    for b in BUCKETS:
        out[f"pct_hands_{b}"] = round(100 * hc.get(b, 0) / n, 1)

    # time at each table count: sweep over stint intervals (lower-bound intervals, see module doc)
    events = sorted([(_epoch(s["start_utc"]), 1) for s in stints] + [(_epoch(s["end_utc"]), -1) for s in stints],
                    key=lambda x: (x[0], -x[1]))
    secs: Counter = Counter()
    level, prev = 0, None
    for t, d in events:
        if prev is not None and level > 0 and t > prev:
            secs[bucket(level)] += t - prev
            secs["_weighted"] += level * (t - prev)
        level += d
        prev = t
    observed = sum(secs[b] for b in BUCKETS)
    span = max(t1 - t0, 1)
    for b in BUCKETS:
        out[f"min_at_{b}"] = round(secs[b] / 60, 1)
    out["observed_min"] = round(observed / 60, 1)
    # the time average is only trusted when stint intervals cover most of the session
    avg_ok = observed >= 0.5 * span and n >= 30
    out["avg_tables"] = round(secs["_weighted"] / observed, 2) if observed and avg_ok else None

    modal = max(BUCKETS, key=lambda b: hc.get(b, 0))
    out["tabling_class"] = CLASS_NAMES[modal]

    flags = []
    if blitz_unknown_hands:
        flags.append("blitz_entry_unknown")
    if n < 30:
        flags.append("few_hands")
    if hc.get(modal, 0) / n < 0.75:
        flags.append("mixed_table_counts")
    higher = sum(v for b, v in hc.items() if BUCKETS.index(b) > BUCKETS.index(modal))
    if out["max_tables"] > int(modal.rstrip("+")) and higher / n < 0.05:
        flags.append("brief_overlap_only")       # e.g. opened a new table just before closing the old one
    if stints and sum(1 for s in stints if s["n_hands"] == 1) / len(stints) > 0.25:
        flags.append("many_one_hand_stints")
    if not avg_ok:
        flags.append("avg_not_reliable")
    out["tabling_flags"] = ";".join(flags)
    return out
