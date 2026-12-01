"""Stack-chain check: an automatic, hand-history-only stand-in for the cashier check.

At one table, hero's stack at the start of a hand should equal hero's stack at the start of the
previous hand plus what hero won or lost in it. When it doesn't, something happened between the hands:

  match        stack carried over to the cent
  explained    exactly one blind (sb, bb or sb+bb) less than expected: a blind posted on a hand hero
               was not dealt into, so ACR didn't write that hand to hero's history (same rule as cashier.py)
  top_up       more money than expected: a top-up / rebuy (or, rarely, a missing hand hero won)
  CHECK        less money than expected and not one blind: most likely a missing hand

Only consecutive hands in the same table stint are compared (see tabling.py), because a new stint can
start with a fresh buy-in. Standard library only.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import List

from .tabling import STINT_GAP_SECONDS


def _epoch(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def _cents(x) -> int:
    return int(round(float(x) * 100))


def check(cur: sqlite3.Cursor) -> List[dict]:
    """One row per consecutive pair of hero hands at the same table (within a stint)."""
    rows = cur.execute("""
        SELECT h.hand_id, h.played_at_utc, h.table_key, h.sb, h.bb, p.start_stack, r.hero_net
        FROM hands h
        JOIN hand_players p ON p.hand_id = h.hand_id AND p.player = 'HERO'
        JOIN hand_results r ON r.hand_id = h.hand_id
        ORDER BY h.table_key, h.played_at_utc, h.hand_id""").fetchall()
    out = []
    prev = None
    for hid, at, key, sb, bb, stack, net in rows:
        t = _epoch(at)
        if prev and prev["key"] == key and t - prev["t"] <= STINT_GAP_SECONDS:
            expected = prev["stack"] + prev["net"]
            actual = _cents(stack)
            diff = actual - expected
            sbc, bbc = _cents(sb), _cents(bb)
            if diff == 0:
                status = "match"
            elif -diff in (sbc, bbc, sbc + bbc):
                status = "explained"
            elif diff > 0:
                status = "top_up"
            else:
                status = "CHECK"
            out.append({"hand_id": hid, "prev_hand_id": prev["hid"], "table_key": key,
                        "expected": expected / 100, "actual": actual / 100, "diff": diff / 100, "status": status})
        prev = {"hid": hid, "key": key, "t": t, "stack": _cents(stack), "net": _cents(net)}
    return out
