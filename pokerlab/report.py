"""Descriptive summaries and exports.

Everything here is DESCRIPTIVE: counts, frequencies, sizes and results in
your own hands. Each number is an observation about this sample. The report
deliberately adds confidence intervals to win rates so it is obvious how much
(or how little) a sample can say.

Outputs (all local):
  data/reports/summary.md          readable report
  data/reports/*.csv               each summary table as CSV
  data/exports/*.csv               full tables for pandas / R / scikit-learn
  data/exports/hero_decisions.csv  one row per decision you made, with ONLY
                                   information available at that moment
"""
from __future__ import annotations

import csv
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

from .storage import data_paths

SCOPE = "h.game = 'NLHE' AND h.is_bomb_pot = 0 AND h.analysis_ok = 1"
POS_ORDER = ["UTG", "UTG+1", "UTG+2", "UTG+3", "UTG+4", "LJ", "HJ", "CO", "BTN", "SB", "BB"]


def _pos_key(p: Optional[str]) -> int:
    return POS_ORDER.index(p) if p in POS_ORDER else 99


def quantile(values: Sequence[float], q: float) -> Optional[float]:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def winrate(net_bb: Sequence[float]):
    """bb/100 with a rough 95% interval (normal approximation)."""
    n = len(net_bb)
    if n < 2:
        return n, None, None
    mean = sum(net_bb) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in net_bb) / (n - 1))
    half = 1.96 * sd / math.sqrt(n)
    return n, mean * 100, half * 100


def pct(a: float, b: float) -> str:
    return "–" if not b else f"{100 * a / b:.1f}%"


def fmt(x: Optional[float], nd: int = 1) -> str:
    return "–" if x is None else f"{x:,.{nd}f}"


class Report:
    def __init__(self, reports_dir: Path):
        self.dir = reports_dir
        self.md: List[str] = []

    def h(self, text: str, level: int = 2) -> None:
        self.md += ["", "#" * level + " " + text, ""]

    def p(self, text: str) -> None:
        self.md += [text, ""]

    def table(self, name: str, headers: List[str], rows: List[list]) -> None:
        self.md.append("| " + " | ".join(headers) + " |")
        self.md.append("|" + "|".join("---" for _ in headers) + "|")
        for r in rows:
            self.md.append("| " + " | ".join(str(c) for c in r) + " |")
        self.md.append("")
        with open(self.dir / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(headers)
            w.writerows(rows)


def export_tables(con: sqlite3.Connection, exports: Path) -> List[str]:
    exports.mkdir(parents=True, exist_ok=True)
    written = []
    queries = {
        "hands": "SELECT * FROM hands ORDER BY played_at_utc, hand_id",
        "hand_players": "SELECT * FROM hand_players ORDER BY hand_id, seat",
        "actions": "SELECT * FROM actions ORDER BY hand_id, seq",
        "hand_results": "SELECT * FROM hand_results ORDER BY hand_id",
        "parse_issues": "SELECT * FROM parse_issues ORDER BY issue_id",
        "table_stints": "SELECT * FROM table_stints ORDER BY stint_id",
        "stack_chain": "SELECT * FROM stack_chain ORDER BY hand_id",
        # The ML-ready table: pre-decision information + the decision itself. No results.
        "hero_decisions": f"""
            SELECT a.hand_id, h.played_at_utc, h.stakes, h.bb, h.max_seats, h.n_dealt,
                   a.seq, a.street, a.position, h.hero_cards, h.hero_hand_class,
                   CASE a.street WHEN 'preflop' THEN NULL
                                 WHEN 'flop' THEN h.flop
                                 WHEN 'turn' THEN h.flop || ' ' || h.turn
                                 ELSE h.flop || ' ' || h.turn || ' ' || h.river END AS board_visible,
                   a.n_active_before, a.pot_before_bb, a.to_call_bb, a.stack_before_bb, a.eff_stack_bb,
                   a.raises_before, a.facing,
                   CASE WHEN a.street = 'preflop' THEN NULL ELSE h.hero_was_pf_aggressor END
                        AS hero_was_pf_aggressor,
                   a.action, a.amount_bb, a.to_amount_bb, a.size_pct_pot, a.is_all_in
            FROM actions a JOIN hands h USING (hand_id)
            WHERE a.is_hero = 1 AND a.is_voluntary = 1 AND {SCOPE}
            ORDER BY h.played_at_utc, a.hand_id, a.seq""",
    }
    for name, sql in queries.items():
        cur = con.execute(sql)
        path = exports / f"{name}.csv"
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([d[0] for d in cur.description])
            w.writerows(cur)
        written.append(str(path))
    return written


def build_report(data_dir: Path) -> Path:
    p = data_paths(data_dir)
    if not p["db"].exists():
        raise SystemExit("No database yet. Run: python -m pokerlab build")
    p["reports"].mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p["db"])
    q = lambda sql, *a: con.execute(sql, a).fetchall()  # noqa: E731
    r = Report(p["reports"])

    r.md.append("# Poker Data Lab – descriptive summary")
    r.p(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC from `{p['db'].name}`. "
        "All numbers are **observations about this sample of your hands**, not conclusions about "
        "your strategy. See *How to read this* at the end.")

    # ---------------------------------------------------------------- 1
    r.h("1. Data inventory and parse quality")
    n_files = q("SELECT COUNT(*) FROM source_files")[0][0]
    n_hands = q("SELECT COUNT(*) FROM hands")[0][0]
    n_ok = q("SELECT COUNT(*) FROM hands WHERE analysis_ok = 1")[0][0]
    acc = q("SELECT SUM(accounting_ok), COUNT(*) FROM hand_results")[0]
    r.p(f"- Files: **{n_files}**  \n- Hands loaded: **{n_hands:,}** "
        f"({n_ok:,} with no warnings)  \n- Money check (chips in = paid out + rake + jackpot fee): "
        f"**{acc[0]:,} / {acc[1]:,}** hands balance exactly")
    rows = q("SELECT severity, code, COUNT(*) FROM parse_issues GROUP BY 1, 2 ORDER BY 1, 3 DESC")
    if rows:
        r.p("Issues found while parsing (details with redacted lines in `exports/parse_issues.csv`):")
        r.table("parse_issues_summary", ["severity", "code", "count"], [list(x) for x in rows])
        r.p("*error* = hand skipped; *warning* = hand loaded but excluded from analysis; *info* = no action.")
    else:
        r.p("No parse issues.")

    r.p("Hands by game type (all loaded hands):")
    r.table("hands_by_game", ["game", "hands", "bomb pots"],
            [list(x) for x in q("SELECT game, COUNT(*), SUM(is_bomb_pot) FROM hands GROUP BY game ORDER BY 2 DESC")])
    r.p("NLHE hands by stakes and by month:")
    r.table("nlhe_by_stakes", ["stakes", "hands"], [list(x) for x in q(
        "SELECT stakes, COUNT(*) FROM hands WHERE game='NLHE' GROUP BY stakes ORDER BY MIN(bb)")])
    r.table("nlhe_by_month", ["month", "hands"], [list(x) for x in q(
        "SELECT substr(played_at_utc,1,7), COUNT(*) FROM hands WHERE game='NLHE' GROUP BY 1 ORDER BY 1")])

    scope_n = q(f"SELECT COUNT(*) FROM hands h WHERE {SCOPE}")[0][0]
    r.h("Analysis scope", 3)
    r.p(f"Sections 2–5 use **{scope_n:,} hands**: No-Limit Hold'em, bomb pots excluded, hands with "
        "any parse warning or money mismatch excluded. Stakes are mixed, so sizes and results are in "
        "**big blinds (bb)**, which puts different stakes on one scale.")

    # ---------------------------------------------------------------- 2
    r.h("2. Preflop tendencies by position")
    rows = q(f"""SELECT h.hero_position, COUNT(*), SUM(hero_vpip), SUM(hero_pfr),
                        SUM(hero_3bet_opp), SUM(hero_3bet), SUM(hero_saw_flop)
                 FROM hands h WHERE {SCOPE} GROUP BY 1""")
    rows.sort(key=lambda x: _pos_key(x[0]))
    tot = [sum(x[i] or 0 for x in rows) for i in range(1, 7)]
    out = [[pos, n, pct(v, n), pct(pf, n), f"{pct(tb, o)} ({o})", pct(sf, n)]
           for pos, n, v, pf, o, tb, sf in rows]
    out.append(["**all**", tot[0], pct(tot[1], tot[0]), pct(tot[2], tot[0]),
                f"{pct(tot[4], tot[3])} ({tot[3]})", pct(tot[5], tot[0])])
    r.table("preflop_by_position", ["position", "hands", "VPIP", "PFR", "3-bet % (opportunities)", "saw flop"], out)
    r.p("VPIP = voluntarily put money in preflop (call or raise; posting a blind does not count). "
        "PFR = raised preflop. 3-bet % = raised when facing exactly one raise, out of the times that spot came up.")

    # ---------------------------------------------------------------- 3
    r.h("3. Action frequencies")
    rows = q(f"""SELECT a.street, a.action, COUNT(*) FROM actions a JOIN hands h USING(hand_id)
                 WHERE a.is_hero=1 AND a.is_voluntary=1 AND {SCOPE} GROUP BY 1,2""")
    acts = ["fold", "check", "call", "bet", "raise"]
    grid = {}
    for st, ac, n in rows:
        grid.setdefault(st, {})[ac] = n
    out = []
    for st in ["preflop", "flop", "turn", "river"]:
        g = grid.get(st, {})
        total = sum(g.values())
        out.append([st, total] + [pct(g.get(a, 0), total) for a in acts])
    r.table("actions_by_street", ["street", "decisions"] + acts, out)

    r.p("Preflop, split by what you were facing when you acted:")
    rows = q(f"""SELECT a.facing, a.action, COUNT(*) FROM actions a JOIN hands h USING(hand_id)
                 WHERE a.is_hero=1 AND a.is_voluntary=1 AND a.street='preflop' AND {SCOPE} GROUP BY 1,2""")
    grid = {}
    for f, ac, n in rows:
        grid.setdefault(f, {})[ac] = n
    out = []
    for f in ["unopened", "limped", "facing_open", "facing_3bet", "facing_4bet_plus"]:
        g = grid.get(f, {})
        total = sum(g.values())
        if total:
            out.append([f, total] + [pct(g.get(a, 0), total) for a in acts])
    r.table("preflop_by_facing", ["facing", "decisions"] + acts, out)
    r.p("A 'check' preflop is the big blind checking an unraised pot. Postflop, split by facing:")
    rows = q(f"""SELECT a.street, a.facing, a.action, COUNT(*) FROM actions a JOIN hands h USING(hand_id)
                 WHERE a.is_hero=1 AND a.is_voluntary=1 AND a.street!='preflop' AND {SCOPE} GROUP BY 1,2,3""")
    grid = {}
    for st, f, ac, n in rows:
        grid.setdefault((st, f), {})[ac] = n
    out = []
    for st in ["flop", "turn", "river"]:
        for f in ["no_bet", "facing_bet", "facing_raise", "facing_3bet_plus"]:
            g = grid.get((st, f), {})
            total = sum(g.values())
            if total:
                out.append([st, f, total] + [pct(g.get(a, 0), total) for a in acts])
    r.table("postflop_by_facing", ["street", "facing", "decisions"] + acts, out)

    # ---------------------------------------------------------------- 4
    r.h("4. Bet sizes")
    rows = q(f"""SELECT a.position, a.to_amount_bb FROM actions a JOIN hands h USING(hand_id)
                 WHERE a.is_hero=1 AND a.street='preflop' AND a.action='raise' AND a.facing IN ('unopened','limped')
                   AND {SCOPE}""")
    by = {}
    for pos, v in rows:
        by.setdefault(pos, []).append(v)
    out = [[pos, len(v), fmt(quantile(v, .25), 2), fmt(quantile(v, .5), 2), fmt(quantile(v, .75), 2)]
           for pos, v in sorted(by.items(), key=lambda x: _pos_key(x[0]))]
    r.p("Your preflop open-raise size (raise *to*, in bb), first raise in the pot:")
    r.table("open_raise_size", ["position", "opens", "25th pct", "median", "75th pct"], out)

    rows = q(f"""SELECT a.street, a.action, a.size_pct_pot FROM actions a JOIN hands h USING(hand_id)
                 WHERE a.is_hero=1 AND a.street!='preflop' AND a.action IN ('bet','raise')
                   AND a.size_pct_pot IS NOT NULL AND {SCOPE}""")
    by = {}
    for st, ac, v in rows:
        by.setdefault((st, ac), []).append(v)
    buckets = [(0, .34, "<⅓ pot"), (.34, .55, "⅓–½"), (.55, .8, "½–¾"), (.8, 1.05, "¾–pot"), (1.05, 99, ">pot")]
    out = []
    for st in ["flop", "turn", "river"]:
        for ac in ["bet", "raise"]:
            v = by.get((st, ac), [])
            if not v:
                continue
            dist = [pct(sum(1 for x in v if lo <= x < hi), len(v)) for lo, hi, _ in buckets]
            out.append([st, ac, len(v), fmt(100 * quantile(v, .5), 0) + "%"] + dist)
    r.p("Postflop bet and raise sizes as a share of the pot. For bets: bet ÷ pot. For raises: "
        "the extra amount beyond a call ÷ the pot after calling.")
    r.table("postflop_sizes", ["street", "action", "n", "median"] + [b[2] for b in buckets], out)

    # ---------------------------------------------------------------- 5
    r.h("5. Results (observed)")
    rows = q(f"""SELECT h.stakes, h.bb, res.hero_net, res.hero_net_bb FROM hands h JOIN hand_results res USING(hand_id)
                 WHERE {SCOPE}""")
    by = {}
    for stakes, bbv, net, net_bb in rows:
        by.setdefault((bbv, stakes), []).append((net, net_bb))
    out = []
    for (bbv, stakes), v in sorted(by.items()):
        n, wr, half = winrate([x[1] for x in v])
        out.append([stakes, n, fmt(sum(x[0] for x in v), 2), fmt(sum(x[1] for x in v), 1), fmt(wr),
                    "–" if half is None else f"{wr - half:,.0f} to {wr + half:,.0f}"])
    allbb = [x[3] for x in rows]
    n, wr, half = winrate(allbb)
    out.append(["**all (bb)**", n, "–", fmt(sum(allbb), 1), fmt(wr),
                "–" if half is None else f"{wr - half:,.0f} to {wr + half:,.0f}"])
    r.table("results_by_stakes", ["stakes", "hands", "net $", "net bb", "bb/100", "rough 95% range for bb/100"], out)
    r.p("Dollar totals add stakes together, so the bb columns are the comparable ones. "
        "The 95% range is a normal approximation from the hand-to-hand spread. When it straddles zero, "
        "this sample cannot tell a winning rate from a losing one at that stake.")

    rows = q(f"""SELECT h.hero_position, res.hero_net_bb FROM hands h JOIN hand_results res USING(hand_id)
                 WHERE {SCOPE}""")
    by = {}
    for pos, v in rows:
        by.setdefault(pos, []).append(v)
    out = []
    for pos, v in sorted(by.items(), key=lambda x: _pos_key(x[0])):
        n, wr, half = winrate(v)
        out.append([pos, n, fmt(sum(v), 1), fmt(wr), "–" if half is None else f"± {half:,.0f}"])
    r.table("results_by_position", ["position", "hands", "net bb", "bb/100", "± (95%)"], out)
    r.p("Blinds usually show negative results for every player, because you pay into the pot "
        "before seeing cards. That is expected and is not evidence of a leak by itself.")

    rows = q(f"""SELECT res.hero_went_to_showdown, COUNT(*), SUM(res.hero_net_bb) FROM hands h
                 JOIN hand_results res USING(hand_id) WHERE {SCOPE} GROUP BY 1""")
    out = [["went to showdown" if sd else "no showdown", n, fmt(s, 1)] for sd, n, s in rows]
    r.table("results_by_showdown", ["", "hands", "net bb"], out)

    # ---------------------------------------------------------------- 6
    r.h("How to read this")
    r.p("**Observations vs conclusions.** Every table above describes what happened in these hands. "
        "None of them says whether a decision was right. A high fold rate or a negative result in "
        "some spot is a *question worth investigating*, not a diagnosed leak.\n\n"
        "**Sample size.** No-limit results swing hard from hand to hand. Even tens of thousands of hands "
        "can leave a win rate uncertain by several bb/100, and splits by position or stake have far "
        "fewer hands each. Frequencies (VPIP, fold %) settle much faster than results, which is why "
        "studying *decisions* is more informative than studying *outcomes*.\n\n"
        "**Mixed context.** These hands span different stakes, sites/table types and years. Behaviour "
        "may differ between them, so pooled numbers can hide differences.\n\n"
        "**For future modelling.** `exports/hero_decisions.csv` holds only what was known when each "
        "decision was made. Results live separately in `hand_results`. Never join results into "
        "features for a model that predicts or judges a decision.")

    out_path = p["reports"] / "summary.md"
    out_path.write_text("\n".join(r.md) + "\n", encoding="utf-8")
    export_tables(con, p["exports"])
    con.close()
    return out_path
