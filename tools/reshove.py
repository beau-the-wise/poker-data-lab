"""Jam-or-fold at 10-15 bb facing one open: chip-EV of re-jamming, for your real spots and as a chart.

The model (all in big blinds, chips not tournament money):
  * Opener raised from a seat with a typical opening range (OPEN_PCT, by seat). Facing your jam, they call with every
    hand in that range that has enough equity, against the range they think you jam with, to pay the price they're
    offered (a rational caller). The scenario is how wide they think you jam (JAM_SCENARIOS): the wider, the more they call.
  * Players still to act behind you wake up with a premium (top PREMIUM_PCT) independently; if one does, they call
    and you're up against a premium range.
  * Jamming is compared with folding (folding = 0: what you already put in is gone either way).
  * EV(jam) = P(everyone folds) * pot + P(called) * (equity * final pot - chips you add)

Chip-EV ignores ICM (payout pressure near the bubble and at final tables), which makes some marginal jams worse there.
Calling instead of jamming isn't modelled (it needs postflop play), so this is a jam-or-fold baseline.
"""
from __future__ import annotations

import sqlite3
import zlib
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

import equity as eqm

OPEN_PCT = {"UTG": 14, "UTG+1": 15, "UTG+2": 16, "LJ": 18, "HJ": 22, "CO": 28, "BTN": 40, "SB": 45}
JAM_SCENARIOS = {"they think you jam 15%": 15, "they think you jam 25%": 25, "they think you jam 35%": 35}
PREMIUM_PCT = 3.0          # 99+, AQs+, AKo: what wakes up behind you
TRIALS = 12000

_RANKING = None


def ranking() -> list[str]:
    global _RANKING
    if _RANKING is None:
        _RANKING = eqm.rank_by_strength()
    return _RANKING


def _seed(*key) -> np.random.Generator:
    # stable across runs (Python's built-in hash() of strings changes every run)
    return np.random.default_rng(zlib.crc32(repr(key).encode()))


@lru_cache(maxsize=None)
def eq_vs_classes(hc: str, classes: tuple) -> float:
    return eqm.class_equity_vs_range(hc, list(classes), TRIALS, _seed(hc, classes))


def eq_vs_top(hc: str, pct: float) -> float:
    return eq_vs_classes(hc, tuple(eqm.top_range(ranking(), pct)))


@lru_cache(maxsize=None)
def villain_eq(jam_pct: float) -> dict:
    """Each hand class's equity against your jamming range (top jam_pct%)."""
    return {hc: eq_vs_top(hc, jam_pct) for hc in eqm.hand_classes()}


@lru_cache(maxsize=None)
def calling_range(opener: str, need: float, jam_pct: float) -> tuple:
    """Hands in the opener's range with at least `need` equity against your jam range."""
    ve = villain_eq(jam_pct)
    return tuple(h for h in eqm.top_range(ranking(), OPEN_PCT.get(opener, 20)) if ve[h] >= need)


def ev_jam(hc: str, opener: str, pot: float, hero_rem: float, hero_posted: float, open_to: float,
           opener_rem_total: float, behind: int, jam_pct: float) -> float:
    """Chip-EV of jamming minus folding, in bb."""
    w = 1 - (1 - PREMIUM_PCT / 100) ** max(behind, 0)          # someone behind wakes up
    H = hero_posted + hero_rem                                  # hero's total street commitment if jamming
    # called by the opener: they pay (matched - open_to) to win the final pot
    matched = min(H, opener_rem_total)
    final_o = pot + (matched - hero_posted) + (matched - open_to)
    need = round((matched - open_to) / final_o, 2)
    calls = calling_range(opener, need, jam_pct)
    open_c = sum(eqm.n_combos(h) for h in eqm.top_range(ranking(), OPEN_PCT.get(opener, 20)))
    c = sum(eqm.n_combos(h) for h in calls) / open_c
    ev_called_o = (eq_vs_classes(hc, calls) * final_o - (matched - hero_posted)) if calls else 0.0
    # called by someone behind (assumed to cover you; opener steps aside)
    final_b = pot + hero_rem + H
    ev_called_b = eq_vs_top(hc, PREMIUM_PCT) * final_b - hero_rem
    ev_opener_branch = (1 - c) * pot + c * ev_called_o
    return (1 - w) * ev_opener_branch + w * ev_called_b


# ------------------------------------------------------------------ your spots
def load_spots(db: Path, lo: float = 10, hi: float = 15) -> pd.DataFrame:
    """Hero's first decision at lo-hi bb facing exactly one non-all-in open and no callers."""
    con = sqlite3.connect(db)
    h = pd.read_sql(f"""SELECT h.hand_id, h.hero_start_stack_bb AS S, h.hero_position AS pos, h.hero_hand_class AS hc,
                               h.hero_cards AS cards, h.bb, h.n_dealt, t.ante, t.tournament_id, h.played_at_utc
                        FROM hands h JOIN tourney_hands t USING (hand_id)
                        WHERE h.analysis_ok = 1 AND h.hero_start_stack_bb BETWEEN {lo} AND {hi}""", con)
    a = pd.read_sql("SELECT * FROM actions WHERE street = 'preflop'", con)
    p = pd.read_sql("SELECT hand_id, position, start_stack_bb FROM hand_players", con)
    con.close()
    a = a[a.hand_id.isin(h.hand_id)]
    rows = []
    for hid, g in a.groupby("hand_id"):
        g = g.sort_values("seq")
        hero = g[(g.is_hero == 1) & (g.is_voluntary == 1)]
        if not len(hero):
            continue
        d = hero.iloc[0]
        before = g[(g.seq < d.seq) & (g.is_voluntary == 1)]
        raises, calls = before[before.action == "raise"], before[before.action == "call"]
        if len(raises) != 1 or len(calls) or raises.iloc[0].is_all_in:
            continue
        o = raises.iloc[0]
        rows.append({"hand_id": hid, "opener": o.position, "open_to": o.to_amount_bb, "pot": d.pot_before_bb,
                     "hero_rem": d.stack_before_bb,
                     "hero_posted": g[(g.is_hero == 1) & g.action.isin(["post_sb", "post_bb"])].amount_bb.sum(),
                     "acted_before": before.position.nunique(), "action": d.action, "is_jam": d.is_all_in})
    s = pd.DataFrame(rows).merge(h, on="hand_id")
    s = s.merge(p.rename(columns={"position": "opener", "start_stack_bb": "opener_start"}), on=["hand_id", "opener"])
    s["ante_bb"] = s.ante / s.bb
    s["opener_rem_total"] = s.opener_start - s.ante_bb                  # opener's chips available this street
    s["behind"] = s.n_dealt - 1 - s.acted_before
    s["did"] = np.where(s.action == "fold", "fold", np.where(s.is_jam == 1, "jam", s.action))
    return s


def score_spots(s: pd.DataFrame) -> pd.DataFrame:
    s = s.copy()
    for name, j in JAM_SCENARIOS.items():
        s[f"ev_jam [{name}]"] = [ev_jam(r.hc, r.opener, r.pot, r.hero_rem, r.hero_posted, r.open_to, r.opener_rem_total, r.behind, j)
                                 for r in s.itertuples()]
    return s


# ------------------------------------------------------------------ chart
def chart(hero_pos: str, opener: str, stack: float = 12.5, ante: float = 0.125, players: int = 8, jam_pct: float = 25) -> pd.Series:
    """EV(jam) for all 169 classes in a standard spot: everyone on `stack` bb, opener min-raises to 2 bb."""
    posted = {"SB": 0.5, "BB": 1.0}.get(hero_pos, 0.0)
    pot = 1.5 + players * ante + 2.0
    order = ["UTG", "UTG+1", "UTG+2", "LJ", "HJ", "CO", "BTN", "SB", "BB"][-players:] if players < 9 else \
            ["UTG", "UTG+1", "UTG+2", "LJ", "HJ", "CO", "BTN", "SB", "BB"]
    behind = len(order) - 1 - order.index(hero_pos) if hero_pos in order else 0
    hero_rem = stack - ante - posted
    return pd.Series({hc: ev_jam(hc, opener, pot, hero_rem, posted, 2.0, stack - ante, behind, jam_pct)
                      for hc in eqm.hand_classes()})


# ------------------------------------------------------------------ calls (estimate)
# Share of raw equity a hand actually turns into chips when it calls out of position with ~10-15 bb. Short stacks
# realise more than deep ones (low stack-to-pot ratio: hands get all-in early). Rough, standard-style assumptions.
REALISATION = {"base": 0.50, "pair": 0.85, "suited": 0.12, "connected": 0.08, "one_gap": 0.04,
               "ace": 0.15, "king": 0.10, "queen_jack": 0.06, "second_card_9_plus": 0.05, "max": 0.88}
CALL_MARGIN = 0.10         # a call must beat folding by this many bb: the call value is an estimate, the jam value isn't


def realisation(hc: str) -> float:
    """Smooth estimate built from hand features (pairs, suitedness, connectedness, high cards)."""
    R_ = REALISATION
    a, b = eqm.RANKS.index(hc[0]), eqm.RANKS.index(hc[1])
    if a == b:
        return R_["pair"]
    r = R_["base"]
    r += R_["suited"] if hc.endswith("s") else 0
    r += R_["connected"] if a - b == 1 else R_["one_gap"] if a - b == 2 else 0
    r += R_["ace"] if hc[0] == "A" else R_["king"] if hc[0] == "K" else R_["queen_jack"] if hc[0] in "QJ" else 0
    r += R_["second_card_9_plus"] if b >= eqm.RANKS.index("9") else 0
    return min(r, R_["max"])


def ev_call(hc: str, opener: str, pot: float, to_call: float) -> float:
    """Estimated chip-EV of calling minus folding: realised equity vs the opener's whole range, at the price paid."""
    return realisation(hc) * eq_vs_top(hc, OPEN_PCT.get(opener, 20)) * (pot + to_call) - to_call


def action_chart(hero_pos: str, opener: str, **kw) -> pd.DataFrame:
    """Jam, call or fold for every hand: jam EV from the unexploitable chart, call EV from the estimate above."""
    jam, settled = consistent_chart(hero_pos, opener, **kw)
    ante, players = kw.get("ante", 0.125), kw.get("players", 8)
    posted = {"SB": 0.5, "BB": 1.0}.get(hero_pos, 0.0)
    pot, to_call = 1.5 + players * ante + 2.0, 2.0 - posted
    df = pd.DataFrame({"jam": jam, "call": {hc: ev_call(hc, opener, pot, to_call) for hc in jam.index}})
    df["fold"] = 0.0
    call_counts = df.call - CALL_MARGIN                       # discounted for uncertainty when choosing
    best = np.select([(df.jam >= call_counts) & (df.jam > 0), call_counts > 0], ["jam", "call"], "fold")
    df["best"] = best
    df["best_ev"] = np.select([best == "jam", best == "call"], [df.jam, df.call], 0.0)
    return df


def consistent_chart(hero_pos: str, opener: str, start: float = 25, **kw) -> tuple[pd.Series, float]:
    """A chart the opener can't exploit: they're assumed to know the range it jams.
    Iterate (guess your range -> opener's best calls -> your best jams) until the range stops moving."""
    j, seen = float(start), []
    for _ in range(12):
        ev = chart(hero_pos, opener, jam_pct=j, **kw)
        new = float(round(max(3.0, eqm.range_pct([h for h, v in ev.items() if v > 0]))))
        if abs(new - j) <= 1 or new in seen:                 # settled (or bouncing between two close values)
            j = new if abs(new - j) <= 1 else round((new + j) / 2)
            return chart(hero_pos, opener, jam_pct=j, **kw), j
        seen.append(j)
        j = round((j + new) / 2)                             # damped step
    return chart(hero_pos, opener, jam_pct=j, **kw), j
