"""Post-session review for Poker Data Lab.

    python tools\\session_review.py            import new cash hands, review your latest session, open the page
    python tools\\session_review.py --list     list recent sessions
    python tools\\session_review.py --session 3      review the 3rd most recent session
    python tools\\session_review.py --no-import      skip importing (just re-review)

What it does
  1. Looks for new CASH-GAME hand-history files (normal tables and Blitz) in the ACR folder and in
     HM3's archive folder (HM3 moves files there after it imports them). Tournament files are left alone:
     the parser doesn't support them. Original files are only read, never changed or moved.
  2. Imports them with pokerlab's own importer, rebuilds the database and the main report.
  3. Splits your hands into sessions (a gap of 30+ minutes starts a new one) and writes a review page for
     the chosen session to data\\reports\\sessions\\.

Uses only pokerlab itself plus pandas and matplotlib. Makes no network connections.
"""
from __future__ import annotations

import argparse
import base64
import html
import io
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cashier import to_local                                  # noqa: E402
from pokerlab import tabling                                  # noqa: E402
from pokerlab.report import build_report                      # noqa: E402
from pokerlab.storage import build_database, data_paths, import_files   # noqa: E402

DATA = ROOT / "data"
SOURCES = [Path(r"C:\ACR Poker\handHistory"), Path(r"C:\HM3Archive")]
CASH_MARKERS = ("CASHID-", "RUSHID-")      # normal cash tables and Blitz; tournaments use other IDs
SESSION_GAP = pd.Timedelta(minutes=30)

# Milestone: when you have this many NEW cash hands (played from MILESTONE_FROM on), come back and
# re-run the bigger analysis (then-vs-now with a 2026 block, and the call-down leak check).
MILESTONE_FROM = pd.Timestamp("2026-11-29", tz="UTC")
MILESTONE_HANDS = 5000

STATS_ORDER = ["VPIP", "PFR", "3-bet", "Steal (CO/BTN/SB)", "BB defend vs open", "Fold to 3-bet",
               "Flop c-bet", "Fold to flop bet", "Postflop aggression", "WTSD", "W$SD"]


# --------------------------------------------------------------------------- import
def find_cash_files() -> list[Path]:
    files = []
    for src in SOURCES:
        if src.is_dir():
            files += [f for f in src.rglob("*.txt") if any(m in f.name for m in CASH_MARKERS)]
    return sorted(files)


def refresh() -> None:
    files = find_cash_files()
    log = import_files(files, DATA) if files else []
    new = [l for l in log if l.startswith("imported:")]
    print(f"cash files found: {len(files)}   new: {len(new)}")
    db = data_paths(DATA)["db"]
    code_newer = db.exists() and max(f.stat().st_mtime for f in (ROOT / "pokerlab").glob("*.py")) > db.stat().st_mtime
    if new or code_newer or not db.exists():     # rebuild after new files OR a pokerlab code change
        c = build_database(DATA)
        print(f"database: {c['hands']:,} hands from {c['files']} files")
        build_report(DATA)
    # tournaments: separate database (data\tourney), see pokerlab/tourney.py
    from pokerlab import tourney
    t_new = [l for l in tourney.import_tourney(SOURCES, DATA) if l.startswith("imported:")]
    tdb = tourney.paths(DATA)["db"]
    if t_new or code_newer or not tdb.exists() or db.stat().st_mtime > tdb.stat().st_mtime:
        c = tourney.build(DATA)
        print(f"tournaments: {len(t_new)} new files; {c['hands']:,} tournament hands, {c['tournaments']} results")
        import tourney_review
        print(f"tournament review: {tourney_review.build_page(*tourney_review.load())}")


# --------------------------------------------------------------------------- data
def load():
    e = data_paths(DATA)["exports"]
    ids = {"hand_id": str}
    hands = pd.read_csv(e / "hands.csv", dtype=ids, parse_dates=["played_at_utc"])
    results = pd.read_csv(e / "hand_results.csv", dtype=ids)
    dec = pd.read_csv(e / "hero_decisions.csv", dtype=ids, parse_dates=["played_at_utc"])
    actions = pd.read_csv(e / "actions.csv", dtype=ids)
    players = pd.read_csv(e / "hand_players.csv", dtype=ids)
    # every loaded cash hand (all games, bomb pots too): used for money, time and sessions
    allh = hands.merge(results, on="hand_id").sort_values("played_at_utc").reset_index(drop=True)
    allh["session"] = (allh.played_at_utc.diff() > SESSION_GAP).cumsum()
    # your share of the rake: rake + jackpot fee, in proportion to how much of the pot you collected
    paid_out = (allh.total_pot - allh.rake - allh.jp_fee).where(lambda s: s > 0)
    allh["hero_rake"] = ((allh.rake + allh.jp_fee) * allh.hero_collected / paid_out).fillna(0)
    # NLHE analysis scope (same as the report): used for the playing-style stats
    nl = allh.query("game == 'NLHE' and is_bomb_pot == 0 and analysis_ok == 1").reset_index(drop=True)
    return allh, nl, dec, actions, players


def sessions_table(allh: pd.DataFrame) -> pd.DataFrame:
    """One row per session, most recent first (index 1 = most recent)."""
    t = allh.groupby("session").agg(start=("played_at_utc", "min"), end=("played_at_utc", "max"),
                                    hands=("hand_id", "size"), net_usd=("hero_net", "sum"),
                                    net_bb=("hero_net_bb", "sum"), rake_usd=("hero_rake", "sum"),
                                    stakes=("stakes", lambda s: ", ".join(s.value_counts().index[:2])),
                                    games=("game", lambda s: ", ".join(s.value_counts().index[:2])))
    t["minutes"] = ((t.end - t.start).dt.total_seconds() / 60).round(0).astype(int)
    t["date"] = to_local(t.start).dt.strftime("%Y-%m-%d %H:%M")
    t = t.join(tabling_by_session(allh))
    t = t.sort_values("start", ascending=False).reset_index()
    t.index = t.index + 1
    return t


TABLING_COLS = (["max_tables", "avg_tables", "tabling_class"]
                + [f"pct_hands_{b}" for b in tabling.BUCKETS] + [f"min_at_{b}" for b in tabling.BUCKETS]
                + ["observed_min", "tabling_flags"])
_tabling_cache: dict = {}


def tabling_by_session(allh: pd.DataFrame) -> pd.DataFrame:
    """Multi-tabling fields for every session (index = session number). Method: pokerlab/tabling.py."""
    key = (len(allh), allh.played_at_utc.max())
    if key in _tabling_cache:
        return _tabling_cache[key]
    stints = pd.read_csv(data_paths(DATA)["exports"] / "table_stints.csv")
    stints["start"] = pd.to_datetime(stints.start_utc, utc=True)
    bounds = allh.groupby("session").played_at_utc.min().sort_index()
    # a stint never spans two sessions (10-min stint gap < 30-min session gap), so its start time places it
    stints["session"] = bounds.index[bounds.searchsorted(stints.start, side="right") - 1]
    by_sess = {s: g.to_dict("records") for s, g in stints.groupby("session")}
    rows = {}
    for sid, g in allh.groupby("session"):
        prof = tabling.session_profile(g.played_at_utc.dt.strftime("%Y-%m-%dT%H:%M:%SZ").tolist(),
                                       g.tables_open.astype(int).tolist(), by_sess.get(sid, []),
                                       int((g.table_key == tabling.BLITZ_UNKNOWN).sum()))
        rows[sid] = {c: prof[c] for c in TABLING_COLS}
    out = pd.DataFrame.from_dict(rows, orient="index")
    _tabling_cache[key] = out
    return out


def write_ledger(allh: pd.DataFrame) -> Path:
    """data/reports/sessions/sessions.csv: every session with time, hands, results and rake (open in Excel)."""
    t = sessions_table(allh).iloc[::-1].reset_index(drop=True)
    t["running_net_usd"] = t.net_usd.cumsum()
    out_dir = data_paths(DATA)["reports"] / "sessions"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "sessions.csv"
    t[["date", "minutes", "hands", "games", "stakes", "net_usd", "net_bb", "rake_usd", "running_net_usd"]
      + TABLING_COLS].round(2).to_csv(out, index=False)
    return out


# --------------------------------------------------------------------------- stats
def stat_inputs(nl: pd.DataFrame, dec: pd.DataFrame) -> dict:
    """For each stat: (opportunities, which of them count as 'yes')."""
    pre = dec[dec.street == "preflop"]
    fl = dec[dec.street == "flop"]
    flop1 = fl.loc[fl.groupby("hand_id").seq.idxmin()] if len(fl) else fl
    post = dec[dec.street != "preflop"]
    saw = nl[nl.hero_saw_flop == 1]
    sd = saw[saw.hero_went_to_showdown == 1]
    return {
        "VPIP": (nl, nl.hero_vpip == 1),
        "PFR": (nl, nl.hero_pfr == 1),
        "3-bet": (nl[nl.hero_3bet_opp == 1], nl.loc[nl.hero_3bet_opp == 1, "hero_3bet"] == 1),
        "Steal (CO/BTN/SB)": (s := pre[(pre.facing == "unopened") & pre.position.isin(["CO", "BTN", "SB"])], s.action == "raise"),
        "BB defend vs open": (s := pre[(pre.facing == "facing_open") & (pre.position == "BB")], s.action != "fold"),
        "Fold to 3-bet": (s := pre[pre.facing == "facing_3bet"], s.action == "fold"),
        "Flop c-bet": (s := flop1[(flop1.hero_was_pf_aggressor == 1) & (flop1.facing == "no_bet")], s.action == "bet"),
        "Fold to flop bet": (s := flop1[flop1.facing == "facing_bet"], s.action == "fold"),
        "Postflop aggression": (s := post[post.action.isin(["bet", "raise", "call"])], s.action.isin(["bet", "raise"])),
        "WTSD": (saw, saw.hero_went_to_showdown == 1),
        "W$SD": (sd, sd.hero_won_at_showdown == 1),
    }


def compare_stats(nl_s, dec_s, nl_b, dec_b) -> pd.DataFrame:
    s_in, b_in = stat_inputs(nl_s, dec_s), stat_inputs(nl_b, dec_b)
    rows = []
    for name in STATS_ORDER:
        (_, ys), (_, yb) = s_in[name], b_in[name]
        n1, x1 = len(ys), int(ys.sum())
        n2, x2 = len(yb), int(yb.sum())
        p1 = x1 / n1 if n1 else np.nan
        p2 = x2 / n2 if n2 else np.nan
        pool = (x1 + x2) / (n1 + n2) if (n1 + n2) else np.nan
        se = np.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2)) if n1 and n2 and 0 < pool < 1 else np.nan
        z = (p1 - p2) / se if se and not np.isnan(se) else np.nan
        rows.append({"stat": name, "session %": 100 * p1, "n": n1, "your usual %": 100 * p2, "z": z})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- call-down detector
def calldowns(nl: pd.DataFrame, dec: pd.DataFrame) -> pd.DataFrame:
    """Hands where you called a river bet of 50%+ pot after also calling on an earlier street,
    tagged with whether the opponent had shown strength (3-bet/4-bet preflop or a postflop raise)."""
    d = dec[dec.hand_id.isin(nl.hand_id)]
    # pot_before already includes the bet you're facing, so the pot it was bet into is pot_before - to_call
    river_call = d[(d.street == "river") & (d.action == "call") & (d.to_call_bb >= 0.5 * (d.pot_before_bb - d.to_call_bb))]
    earlier = d[(d.street.isin(["flop", "turn"])) & (d.action == "call")].hand_id.unique()
    hids = set(river_call.hand_id) & set(earlier)
    out = []
    for hid in hids:
        h = d[d.hand_id == hid]
        tags = []
        if ((h.street == "preflop") & h.facing.isin(["facing_3bet", "facing_4bet_plus"]) & (h.action == "call")).any():
            tags.append("called a 3-bet+ preflop")
        if ((h.street != "preflop") & h.facing.isin(["facing_raise", "facing_3bet_plus"])).any():
            tags.append("faced a postflop raise")
        out.append({"hand_id": hid, "vs strength": bool(tags), "why": ", ".join(tags) or "-"})
    if not out:
        return pd.DataFrame(columns=["hand_id", "vs strength", "why"])
    return pd.DataFrame(out).merge(nl[["hand_id", "played_at_utc", "hero_cards", "hero_net_bb", "hero_won_at_showdown"]], on="hand_id")


# --------------------------------------------------------------------------- replay text
def replay(hid, nl, actions, players) -> str:
    h = nl[nl.hand_id == hid].iloc[0]
    a = actions[actions.hand_id == hid].sort_values("seq")
    p = players[players.hand_id == hid].set_index("position")
    lines = [f"Hand {hid}  {h.stakes}  {h.max_seats}-max   HERO {h.hero_position} with {h.hero_cards}"
             f"  ({p.loc[h.hero_position, 'start_stack_bb']:.0f} bb)"]
    boards = {"flop": h.flop, "turn": h.turn, "river": h.river}
    for street, g in a.groupby("street", sort=False):
        b = boards.get(street)
        # pot when the first real decision is made: blinds and antes already posted
        played = g[~g.action.str.startswith("post")]
        pot = (played if len(played) else g).pot_before_bb.iloc[0]
        lines.append(f"  {street.upper():8}{'  [' + b + ']' if isinstance(b, str) else ''}  pot {pot:.1f} bb")
        for _, r in g.iterrows():
            if r.action.startswith("post") or (street == "preflop" and r.action == "fold" and not r.is_hero):
                continue
            who = "HERO" if r.is_hero else r.position
            amt = f" to {r.to_amount_bb:.1f}" if r.action == "raise" else (f" {r.amount_bb:.1f}" if r.action in ("bet", "call") else "")
            size = (f"  [{100 * r.size_pct_pot:.0f}% pot]" if street != "preflop" and r.action == "bet"
                    and pd.notna(r.size_pct_pot) else "")
            lines.append(f"     {who:6} {r.action}{amt}{' (all-in)' if r.is_all_in else ''}{size}")
    shown = p[(p.player != "HERO") & p.shown_cards.notna()]
    if len(shown):
        lines.append("  SHOWN:  " + ", ".join(f"{pos} {c}" for pos, c in shown.shown_cards.items()))
    lines.append(f"  RESULT: {h.hero_net_bb:+.1f} bb")
    return "\n".join(lines)


# --------------------------------------------------------------------------- page
CSS = """
body{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:920px;margin:2rem auto;padding:0 1rem;color:#1d2330;background:#fafafa}
h1{font-size:1.6rem;margin-bottom:.2rem} h2{margin-top:2.2rem;border-bottom:1px solid #ddd;padding-bottom:.3rem}
.sub{color:#667;margin-top:0} .kpis{display:flex;gap:1rem;flex-wrap:wrap;margin:1.2rem 0}
.kpi{background:#fff;border:1px solid #e3e3e3;border-radius:8px;padding:.7rem 1rem;min-width:120px}
.kpi b{display:block;font-size:1.35rem} .kpi span{color:#667;font-size:.85rem}
table{border-collapse:collapse;width:100%;background:#fff;font-size:.92rem} th,td{padding:.35rem .6rem;border-bottom:1px solid #eee;text-align:right}
th:first-child,td:first-child{text-align:left} th{background:#f2f4f7}
.up{color:#b03a2e;font-weight:600}.down{color:#1f618d;font-weight:600}.muted{color:#999}
pre{background:#fff;border:1px solid #e3e3e3;border-radius:6px;padding:.7rem;font-size:.85rem;overflow-x:auto}
.pos{color:#1e8449}.neg{color:#b03a2e} .note{color:#556;font-size:.9rem}
.bar{background:#e8ebef;border-radius:6px;height:14px;overflow:hidden} .bar i{display:block;height:100%;background:#2e86c1}
"""


def fmt_bb(x):
    return f'<span class="{"pos" if x >= 0 else "neg"}">{x:+.1f} bb</span>'


def chart_png(nl_s: pd.DataFrame) -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(8.5, 2.6))
    ax.plot(range(1, len(nl_s) + 1), nl_s.hero_net_bb.cumsum().values, color="#2e86c1", lw=1.6)
    ax.axhline(0, color="#888", lw=.8)
    ax.set_xlabel("hand"); ax.set_ylabel("bb"); ax.set_title("Running total this session", fontsize=10)
    ax.grid(alpha=.25); fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png", dpi=110); plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def stack_section(all_s) -> list[str]:
    """Automatic check from hand histories alone: does your stack carry over from hand to hand at each table?"""
    sc = pd.read_csv(data_paths(DATA)["exports"] / "stack_chain.csv", dtype={"hand_id": str, "prev_hand_id": str})
    sc = sc[sc.hand_id.isin(all_s.hand_id)]
    P = ["<h2>Stack check</h2>"]
    if not len(sc):
        return P + ['<p class="note">Fewer than two hands at any one table, so there was nothing to chain.</p>']
    n = sc.status.value_counts()
    bad = sc[sc.status == "CHECK"].merge(all_s[["hand_id", "played_at_utc"]], on="hand_id")
    P.append(f'<p>{n.get("match", 0)} of {len(sc)} hand-to-hand stacks carried over to the cent · '
             f'{n.get("top_up", 0)} top-up(s) · {n.get("explained", 0)} explained (blind on a hand you weren\'t dealt) · '
             + (f'<span class="neg"><b>{len(bad)} to check</b></span>' if len(bad) else '<span class="pos">nothing to check</span>')
             + '</p>')
    if len(bad):
        P.append("<table><tr><th>table</th><th>time</th><th>expected</th><th>actual</th><th>difference</th></tr>")
        for _, r in bad.iterrows():
            P.append(f"<tr><td>{html.escape(str(r.table_key))}</td><td>{to_local(r.played_at_utc):%H:%M:%S}</td>"
                     f"<td>${r.expected:.2f}</td><td>${r.actual:.2f}</td><td>{money(r['diff'])}</td></tr>")
        P.append("</table><p class='note'>Less money than the previous hand left you with, and not one blind: most likely a "
                 "hand missing from your history (or you left and re-bought within 10 minutes).</p>")
    return P


def cashier_section(allh, all_s) -> list[str]:
    """Cashier vs hand-history check for the table sessions in this playing session."""
    import cashier
    P = ["<h2>Cashier check</h2>"]
    tx = cashier.ledger()
    if not len(tx):
        return P + ['<p class="note">No cashier data yet. Save your ACR cashier transaction page into '
                    '<code>data\\cashier\\</code> and it will be checked against your hands here.</p>']
    rec = cashier.reconcile(allh, tx)
    s0 = to_local(all_s.played_at_utc.min()) - SESSION_GAP
    s1 = to_local(all_s.played_at_utc.max()) + SESSION_GAP
    mine = rec[(rec.sat_down <= s1) & (rec.left >= s0)] if len(rec) else rec
    a = cashier.account_summary(tx)
    if not len(mine):
        P.append(f'<p class="note">The cashier ledger runs {a["from"][:10]} to {a["to"][:10]} and has no table sessions for '
                 'this session yet. Save a newer cashier page into <code>data\\cashier\\</code> to check it.</p>')
    else:
        P.append("<table><tr><th>table</th><th>sat down</th><th>bought in</th><th>cashed out</th><th>cashier</th>"
                 "<th>hands</th><th>hand histories</th><th>status</th></tr>")
        for _, r in mine.iterrows():
            st = {"match": '<span class="pos">matches</span>',
                  "explained": '<span class="muted">explained: one blind posted on a hand you weren\'t dealt</span>',
                  "no_hands": '<span class="muted">no hand history (cashier only)</span>',
                  "CHECK": f'<span class="neg">CHECK: off by ${r.difference:+.2f}</span>'}[r.status]
            P.append(f"<tr><td>{html.escape(str(r.table))}</td><td>{r.sat_down:%H:%M}</td><td>${r.bought_in:.2f}</td>"
                     f"<td>${r.cashed_out:.2f}</td><td>{money(r.cashier_net)}</td><td>{r.hands}</td><td>{money(r.hand_net)}</td><td>{st}</td></tr>")
        P.append("</table>")
    allrec = {k: int((rec.status == k).sum()) for k in ("match", "explained", "no_hands", "CHECK")} if len(rec) else {}
    P.append(f'<p class="note">Account balance ${a["balance"]:,.2f} at {a["to"]} · ledger {a["transactions"]} transactions since {a["from"][:10]} · '
             f'deposits ${a["deposits"]:,.2f}, withdrawals ${a["withdrawals"]:,.2f} · all table sessions: {allrec.get("match", 0)} match, '
             f'{allrec.get("explained", 0)} explained, {allrec.get("no_hands", 0)} with no hand history, '
             f'{allrec.get("CHECK", 0)} to check'
             + (f' · <b>{a["gaps"]} gap(s) in the balance chain</b> (missing transactions between saved pages)' if a["gaps"] else "")
             + "</p>")
    return P


def yearly_section(allh) -> list[str]:
    """Cash results per year: the cashier (complete) next to the hand database (only hands that still exist)."""
    import cashier
    tx = cashier.ledger()
    if not len(tx):
        return []
    y = cashier.yearly_cash(tx, allh)
    P = ["<h2>Cash results by year</h2>",
         "<table><tr><th>year</th><th>cashier (complete)</th><th>hand histories</th><th>not in hand histories</th>"
         "<th>hands</th><th>table sessions with no hands</th></tr>"]
    for _, r in y.iterrows():
        P.append(f"<tr><td>{int(r.year)}</td><td>{money(r.cashier_net)}</td><td>{money(r.hand_history_net)}</td>"
                 f"<td>{money(r.not_in_hand_history)}</td><td>{int(r.hands):,}</td><td>{int(r.sessions_without_hands)}</td></tr>")
    P.append(f"<tr><td><b>total</b></td><td><b>{money(y.cashier_net.sum())}</b></td><td><b>{money(y.hand_history_net.sum())}</b></td>"
             f"<td><b>{money(y.not_in_hand_history.sum())}</b></td><td>{int(y.hands.sum()):,}</td><td>{int(y.sessions_without_hands.sum())}</td></tr>")
    P.append("</table><p class='note'>Cash games + Blitz, all game types. The cashier saw every table session, including ones "
             "played on another computer or with no tracker running, so it is the true result. The hand histories cover "
             "only sessions whose files still exist: use them for playing-style stats, and the cashier for totals.</p>")
    return P


def money(x):
    return f'<span class="{"pos" if x >= 0 else "neg"}">{"+" if x >= 0 else "−"}${abs(x):,.2f}</span>'


def build_page(allh, nl, dec, actions, players, sess_no: int) -> Path:
    st = sessions_table(allh)
    if sess_no not in st.index:
        raise SystemExit(f"No session #{sess_no}. You have {len(st)} sessions; use --list.")
    row = st.loc[sess_no]
    sid = row.session
    all_s = allh[allh.session == sid]
    nl_s = nl[nl.session == sid]
    start = all_s.played_at_utc.min()
    nl_b = nl[nl.played_at_utc < start]
    if len(nl_b) < 500:                      # first sessions: compare with everything else instead
        nl_b = nl[nl.session != sid]
    dec_s, dec_b = dec[dec.hand_id.isin(nl_s.hand_id)], dec[dec.hand_id.isin(nl_b.hand_id)]
    local = to_local
    n = len(all_s)
    hours = max(row.minutes, 1) / 60

    P = []
    P.append(f"<h1>Session review: {local(start):%a %d %b %Y, %H:%M}</h1>")
    P.append(f'<p class="sub">{n} hands · {row.minutes} min · {html.escape(row.games)} · {html.escape(row.stakes)}</p>')
    P.append('<div class="kpis">'
             f'<div class="kpi"><b>{money(row.net_usd)}</b><span>net winnings (after rake)</span></div>'
             f'<div class="kpi"><b>{fmt_bb(row.net_bb)}</b><span>net in big blinds</span></div>'
             f'<div class="kpi"><b>${row.rake_usd:,.2f}</b><span>rake paid (your share)</span></div>'
             f'<div class="kpi"><b>{money(row.net_usd / hours)}</b><span>per hour</span></div>'
             f'<div class="kpi"><b>{n / hours:.0f}</b><span>hands per hour</span></div></div>')
    P.append(f'<img alt="running total" style="width:100%" src="data:image/png;base64,{chart_png(all_s)}">')
    P += stack_section(all_s)
    P += cashier_section(allh, all_s)

    if not len(nl_s):
        P.append("<p>No No-Limit Hold'em hands in this session, so there are no playing-style stats.</p>")
        return _finish(P, allh, nl, start, local)

    # stats vs usual
    cmp = compare_stats(nl_s, dec_s, nl_b, dec_b)
    P.append("<h2>How you played vs your usual</h2>")
    P.append(f'<p class="note">This session\'s {len(nl_s)} hold\'em hands compared with your {len(nl_b):,} earlier ones.</p>')
    P.append('<p class="note">Highlighted rows differ from your usual by more than chance would explain (|z| ≥ 2). '
             'Grey rows have fewer than 20 spots this session: too few to read anything into.</p>')
    P.append("<table><tr><th>stat</th><th>this session</th><th>spots</th><th>your usual</th><th></th></tr>")
    for _, r in cmp.iterrows():
        cls, flag = "", ""
        if r.n < 20:
            cls = "muted"
        elif pd.notna(r.z) and abs(r.z) >= 2:
            cls = "up" if r.z > 0 else "down"
            flag = "higher than usual" if r.z > 0 else "lower than usual"
        s = "–" if np.isnan(r["session %"]) else f"{r['session %']:.1f}%"
        P.append(f'<tr class="{cls}"><td>{r.stat}</td><td>{s}</td><td>{r.n}</td><td>{r["your usual %"]:.1f}%</td><td>{flag}</td></tr>')
    P.append("</table>")

    # call-down watch
    cd_s = calldowns(nl_s, dec_s)
    cd_b = calldowns(nl_b, dec_b)
    P.append("<h2>Call-down watch</h2>")
    hist = cd_b[cd_b["vs strength"]]
    hist_txt = (f"Historically, when you call a big river bet after the opponent showed strength, you've won "
                f"{100 * hist.hero_won_at_showdown.mean():.0f}% of {len(hist)} such hands, net {hist.hero_net_bb.sum():+.0f} bb."
                if len(hist) else "")
    P.append(f'<p class="note">Your biggest leak candidate from the 99 deep-dive: calling a big river bet (50%+ pot) after '
             f'calling earlier streets, especially when the opponent 3-bet preflop or raised postflop. {hist_txt}</p>')
    if len(cd_s):
        cd_s = cd_s.sort_values(["vs strength", "hero_net_bb"], ascending=[False, True])
        P.append("<table><tr><th>hand</th><th>cards</th><th>vs strength?</th><th>why</th><th>result</th></tr>")
        for _, r in cd_s.iterrows():
            P.append(f"<tr><td>{r.hand_id}</td><td>{html.escape(str(r.hero_cards))}</td><td>{'yes' if r['vs strength'] else 'no'}</td>"
                     f"<td>{r.why}</td><td>{fmt_bb(r.hero_net_bb)}</td></tr>")
        P.append("</table>")
        for hid in cd_s[cd_s["vs strength"]].hand_id:
            P.append(f"<pre>{html.escape(replay(hid, nl, actions, players))}</pre>")
    else:
        P.append("<p>No big river call-downs this session.</p>")

    # biggest pots
    P.append("<h2>Biggest pots</h2>")
    for title, rows in (("Losses", nl_s.nsmallest(3, "hero_net_bb")), ("Wins", nl_s.nlargest(3, "hero_net_bb"))):
        rows = rows[rows.hero_net_bb < 0] if title == "Losses" else rows[rows.hero_net_bb > 0]
        if len(rows):
            P.append(f"<h3>{title}</h3>")
            for hid in rows.hand_id:
                P.append(f"<pre>{html.escape(replay(hid, nl, actions, players))}</pre>")

    return _finish(P, allh, nl, start, local)


def _finish(P, allh, nl, start, local) -> Path:
    # session log
    st = sessions_table(allh)
    P.append("<h2>Your sessions</h2>")
    tot_h = st.minutes.sum() / 60
    P.append('<div class="kpis">'
             f'<div class="kpi"><b>{len(st):,}</b><span>sessions</span></div>'
             f'<div class="kpi"><b>{tot_h:,.0f} h</b><span>time played</span></div>'
             f'<div class="kpi"><b>{st.hands.sum():,}</b><span>hands</span></div>'
             f'<div class="kpi"><b>{money(st.net_usd.sum())}</b><span>lifetime net</span></div>'
             f'<div class="kpi"><b>${st.rake_usd.sum():,.2f}</b><span>lifetime rake paid</span></div></div>')
    P.append("<table><tr><th>date</th><th>minutes</th><th>hands</th><th>stakes</th><th>net</th><th>bb</th><th>rake</th></tr>")
    for _, r in st[st.hands >= 5].head(12).iterrows():
        hl = ' style="background:#fff8dc"' if r.start == start else ""
        P.append(f"<tr{hl}><td>{r.date}</td><td>{r.minutes}</td><td>{r.hands}</td><td>{html.escape(r.stakes)}</td>"
                 f"<td>{money(r.net_usd)}</td><td>{r.net_bb:+.1f}</td><td>${r.rake_usd:.2f}</td></tr>")
    P.append("</table><p class='note'>Every session is also saved to <code>data\\reports\\sessions\\sessions.csv</code> (opens in Excel). "
             "Session time runs from your first hand to your last. Rewards and rakeback aren't in hand histories, so they aren't counted.</p>")

    P += yearly_section(allh)

    # milestone
    new = int((nl.played_at_utc >= MILESTONE_FROM).sum())
    pct = min(100, 100 * new / MILESTONE_HANDS)
    P.append("<h2>Progress to the next deep analysis</h2>")
    P.append(f'<p><b>{new:,} / {MILESTONE_HANDS:,}</b> new cash hands since {MILESTONE_FROM:%d %b %Y}.</p>'
             f'<div class="bar"><i style="width:{pct:.1f}%"></i></div>')
    if new >= MILESTONE_HANDS:
        P.append("<p><b>Milestone reached.</b> Ask Claude to re-run then-vs-now with a new block and re-check the call-down leak.</p>")
    P.append(f'<p class="note">Total cash hands in your lab: {len(nl):,}. Generated {datetime.now():%Y-%m-%d %H:%M}. '
             'Observations, not verdicts: one session is far too small to judge results.</p>')

    out_dir = data_paths(DATA)["reports"] / "sessions"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"session_{local(start):%Y-%m-%d_%H%M}.html"
    out.write_text(f"<!doctype html><html><head><meta charset='utf-8'><title>Session {local(start):%Y-%m-%d}</title>"
                   f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>", encoding="utf-8")
    return out


# --------------------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description="Post-session review")
    ap.add_argument("--session", type=int, default=None,
                    help="number from --list (1 = most recent). Default: most recent session with 20+ hands")
    ap.add_argument("--list", action="store_true", help="list your 15 most recent sessions")
    ap.add_argument("--no-import", action="store_true", help="don't look for new files")
    ap.add_argument("--no-open", action="store_true", help="don't open the page in your browser")
    a = ap.parse_args()

    if not a.no_import:
        refresh()
        import cashier
        t = cashier.import_pages()
        if not t["pages"]:
            print("cashier pages: no new ones in data\\cashier")
    allh, nl, dec, actions, players = load()
    ledger = write_ledger(allh)
    if a.list:
        t = sessions_table(allh).head(15)
        print(t[["date", "minutes", "hands", "net_usd", "net_bb", "rake_usd", "stakes", "max_tables", "tabling_class"]].round(2).to_string())
        print(f"\nfull log: {ledger}")
        return
    sess = a.session
    if sess is None:
        st = sessions_table(allh)
        big = st[st.hands >= 20]
        sess = int(big.index[0]) if len(big) else 1
        if sess != 1:
            print(f"skipping {sess - 1} short session(s) under 20 hands; use --session 1 to review the very latest")
    out = build_page(allh, nl, dec, actions, players, sess)
    print(f"review written: {out}")
    if not a.no_open:
        os.startfile(out)


if __name__ == "__main__":
    main()
