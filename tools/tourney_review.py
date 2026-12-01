"""Tournament review: one page, in order of what matters most.

    python tools\\tourney_review.py            build data\\reports\\tournaments\\tournament_review.html and open it
    python tools\\tourney_review.py --no-open

Story order
  1. The answer          one paragraph: what the data says and what to work on
  2. Bottom line         true result from the cashier (includes promotions), results over time
  3. Where money went    buy-in levels, the $61+ story (variance + one heavy month, re-entries), deep-run math
  4. 10-15 bb check      folding more when short: mostly correct per the equity model in notebook 06; what's left
  5. What to do next     concrete study and game-selection actions, and the numbers to watch
  6. Notes               data sources and limits

Reads data\\tourney\\ (built by `python -m pokerlab tourney`) and the cashier ledger. No network connections.
"""
from __future__ import annotations

import argparse
import base64
import html
import io
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pokerlab import tourney                                        # noqa: E402
from session_review import CSS, fmt_bb, money, replay               # noqa: E402

DATA = ROOT / "data"
DEPTHS = [0, 10, 15, 25, 40, 1e9]
DEPTH_LABELS = ["<10 bb", "10-15 bb", "15-25 bb", "25-40 bb", "40 bb+"]
HIGH = 61            # "$61+" buy-in band (buy-in + fee)
SEATS = ["HJ", "CO", "BTN", "SB", "BB"]


# --------------------------------------------------------------------------- data
def load():
    p = tourney.paths(DATA)
    con = sqlite3.connect(p["db"])
    t = pd.read_sql("SELECT * FROM tournaments", con)
    t["cost"] = t.buy_in + t.fee
    t["won"] = t.prize + t.ticket_value
    t["net"] = t.won - t.cost
    t["pct_field"] = 100 * t.finish / t.players
    t["start"] = pd.to_datetime(t.start_utc, utc=True)
    t["band"] = np.where(t.cost >= HIGH, f"${HIGH}+", np.where(t.cost >= 5, "$5-60", "under $5"))
    t["series"] = t.name.fillna("").str.replace(r" - .*", "", regex=True)
    ids = {"hand_id": str}
    hands = pd.read_csv(p["exports"] / "hands.csv", dtype=ids).merge(
        pd.read_csv(p["exports"] / "hand_results.csv", dtype=ids), on="hand_id")
    hands = hands[hands.analysis_ok == 1].copy()
    hands["tournament_id"] = hands.tournament_id.astype(str)
    hands["band"] = hands.tournament_id.map(t.assign(tournament_id=t.tournament_id.astype(str)).groupby("tournament_id").band.first())
    hands["depth"] = pd.cut(hands.hero_start_stack_bb, DEPTHS, labels=DEPTH_LABELS)
    actions = pd.read_csv(p["exports"] / "actions.csv", dtype=ids)
    players = pd.read_csv(p["exports"] / "hand_players.csv", dtype=ids)
    # hero's first voluntary preflop decision in each hand
    pre = actions[(actions.is_hero == 1) & (actions.is_voluntary == 1) & (actions.street == "preflop")]
    first = pre.sort_values("seq").groupby("hand_id").first().reset_index()
    # was a raise before hero's first decision an all-in? Facing a jam is a call-off decision, not an open:
    # it's far more common when hero is short, so those spots are kept apart.
    r = actions[(actions.is_hero == 0) & (actions.street == "preflop") & (actions.action == "raise")][["hand_id", "seq", "is_all_in"]]
    r = r.merge(first[["hand_id", "seq"]], on="hand_id", suffixes=("", "_hero"))
    jam = r[r.seq < r.seq_hero].groupby("hand_id").is_all_in.max()
    first["open_all_in"] = first.hand_id.map(jam).fillna(0).astype(int)
    first = first.merge(hands[["hand_id", "depth", "band", "hero_position", "hero_hand_class", "played_at_utc"]], on="hand_id")
    con.close()
    return t, hands, actions, players, first


def cashier_totals() -> dict:
    db = DATA / "ledger" / "ledger.sqlite"
    if not db.exists():
        return {}
    con = sqlite3.connect(db)
    q = ",".join("?" * len(tourney.TOURNEY_CATEGORIES))
    t_in, t_out = con.execute(f"SELECT COALESCE(SUM(money_in),0), COALESCE(SUM(money_out),0) FROM cashier_tx "
                              f"WHERE category IN ({q})", tourney.TOURNEY_CATEGORIES).fetchone()
    q = ",".join("?" * len(tourney.PROMO_CATEGORIES))
    promos = pd.read_sql(f"SELECT occurred_local, method, money_in FROM cashier_tx WHERE category IN ({q})",
                         con, params=tourney.PROMO_CATEGORIES)
    con.close()
    return {"net": t_in - t_out, "promos": promos, "promo_total": float(promos.money_in.sum())}


def coverage(t: pd.DataFrame) -> dict:
    """How many cashier tournament entries have summaries (what this page can analyse)."""
    db = DATA / "ledger" / "ledger.sqlite"
    if not db.exists():
        return {}
    con = sqlite3.connect(db)
    tx = pd.read_sql("SELECT description, method, money_in, money_out FROM cashier_tx WHERE category = 'Scheduled Tournament'", con)
    con.close()
    tx["t_id"] = tx.description.str.extract(r"^(\d+) ")[0]
    tx["entry"] = tx.method.isin(["Buy In", "Reentry Buy In"]).astype(int) - (tx.method == "Unregister Buy In").astype(int)
    has = tx.t_id.isin(set(t.tournament_id.astype(str)))
    if not tx.entry.sum():
        return {}
    return {"all": int(tx.entry.sum()), "with": int(tx[has].entry.sum()),
            "net_without": float((tx[~has].money_in - tx[~has].money_out).sum())}


# --------------------------------------------------------------------------- analysis helpers
def rate(s: pd.Series, what) -> float:
    return 100 * (s.isin(what) if isinstance(what, (list, tuple)) else (s == what)).mean() if len(s) else np.nan


def ztest(x1, n1, x2, n2) -> float:
    if not (n1 and n2):
        return np.nan
    p = (x1 + x2) / (n1 + n2)
    se = np.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return (x1 / n1 - x2 / n2) / se if se else np.nan


STRONG_ORDER = "AKQJT98765432"


def continue_score(hc: str) -> float:
    """Rough 'too good to fold vs one min-raise at 10-15 bb' score, for picking example hands only."""
    if not isinstance(hc, str) or len(hc) < 2:
        return -1
    r1, r2 = STRONG_ORDER.index(hc[0]), STRONG_ORDER.index(hc[1])
    suited = hc.endswith("s")
    if hc[0] == hc[1]:
        return 100 - r1
    score = 60 - 3 * r1 - 2 * r2 + (8 if suited else 0)
    if hc[0] == "A":
        score += 25
    if suited and abs(r1 - r2) <= 2:
        score += 10
    return score


# --------------------------------------------------------------------------- chart
def worst_month(t: pd.DataFrame) -> str:
    """'YYYY-MM' with the lowest net (summaries)."""
    return t.groupby(t.start_utc.str[:7]).net.sum().idxmin()


def chart_png(t: pd.DataFrame, promos: pd.DataFrame) -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ev = t[["start", "net"]].rename(columns={"start": "when"})
    if len(promos):
        pr = promos.assign(when=pd.to_datetime(promos.occurred_local).dt.tz_localize("UTC"), net=promos.money_in)[["when", "net"]]
        ev = pd.concat([ev, pr])
    ev = ev.sort_values("when")
    ev["cum"] = ev.net.cumsum()
    fig, ax = plt.subplots(figsize=(8.5, 2.9))
    ax.step(ev.when, ev.cum, where="post", color="#2e86c1", lw=1.6)
    ax.axhline(0, color="#888", lw=.8)
    w0 = pd.Timestamp(worst_month(t) + "-01", tz="UTC")
    ax.axvspan(w0, w0 + pd.offsets.MonthBegin(1), color="#b03a2e", alpha=.08)
    ax.text(w0, ax.get_ylim()[0], f" {w0:%b %Y}\n worst month", fontsize=8, color="#b03a2e", va="bottom")
    peak = ev.loc[ev.cum.idxmax()]
    ax.annotate("peak", (peak.when, peak.cum), xytext=(-150, -6), textcoords="offset points",
                fontsize=8, va="center", arrowprops={"arrowstyle": "->", "color": "#667"})
    ax.set_ylabel("$ (summaries + promotions)")
    ax.set_title("Tournament results over time", fontsize=10)
    ax.grid(alpha=.25)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110)
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


# --------------------------------------------------------------------------- page
def build_page(t, hands, actions, players, first) -> Path:
    cash = cashier_totals()
    vo = first[(first.facing == "facing_open") & (first.open_all_in == 0)]      # one normal (not all-in) open
    jam_share = first[first.facing == "facing_open"].groupby("depth", observed=True).open_all_in.mean()
    mid = vo[vo.depth == "10-15 bb"]
    deep = vo[vo.depth.isin(["15-25 bb", "25-40 bb"])]
    bb_mid, bb_deep = mid[mid.hero_position == "BB"], deep[deep.hero_position == "BB"]
    f_mid, f_deep = rate(bb_mid.action, "fold"), rate(bb_deep.action, "fold")
    z_bb = ztest((bb_mid.action == "fold").sum(), len(bb_mid), (bb_deep.action == "fold").sum(), len(bb_deep))
    all_mid, all_deep = rate(mid.action, "fold"), rate(deep.action, "fold")
    hi, lo = t[t.band == f"${HIGH}+"], t[t.band == "$5-60"]
    wm = worst_month(t)
    feb = t[t.start_utc.str.startswith(wm)]
    wm_label = pd.Timestamp(wm + "-01").strftime("%B %Y")
    pool = hi.prize_pool.median()

    P = [f"<h1>Tournament review</h1>",
         f'<p class="sub">{t.tournament_id.nunique()} tournaments · {len(t)} entries · {len(hands):,} hands · '
         f'{t.start_utc.min()[:10]} to {t.start_utc.max()[:10]}</p>']

    # 1. the answer
    P.append("<h2>The answer</h2>")
    P.append(f"<p><b>Your $5–60 results are strong. The $61+ losses are mostly one missing deep run plus one heavy month. "
             f"The biggest lever is which tournaments you enter, and how many re-entries, more than any single in-game leak.</b></p>"
             f"<p>The one in-game pattern that stood out, folding more at 10–15 bb ({f_mid:.0f}% in the big blind vs {f_deep:.0f}% deeper), "
             f"was checked hand by hand with a jam-or-fold equity model (notebook 06). Most of those folds are correct: short stacks lose the "
             f"implied odds that make weak hands playable deeper. What's left is small: a handful of big-blind defends and a few "
             f"blind-vs-steal jams.</p>")

    # 2. bottom line
    P.append("<h2>1 · Bottom line</h2>")
    kp = ['<div class="kpis">']
    if cash:
        kp.append(f'<div class="kpi"><b>{money(cash["net"] + cash["promo_total"])}</b><span>true result: cashier incl. promotions</span></div>')
        kp.append(f'<div class="kpi"><b>{money(cash["promo_total"])}</b><span>promotions and bonuses</span></div>')
    kp.append(f'<div class="kpi"><b>{money(t.net.sum())}</b><span>prizes − buy-ins (summaries)</span></div>')
    kp.append(f'<div class="kpi"><b>{100 * (t.won > 0).mean():.0f}%</b><span>entries that cashed</span></div>')
    kp.append(f'<div class="kpi"><b>{100 * (t.pct_field <= 10).mean():.0f}%</b><span>finished in the top 10%</span></div></div>')
    P += kp
    P.append(f'<img alt="results over time" style="width:100%" src="data:image/png;base64,{chart_png(t, cash.get("promos", pd.DataFrame()))}">')
    cov = coverage(t)
    if cov:
        P.append(f'<p class="note"><b>What this page can see:</b> {cov["with"]} of {cov["all"]} tournament entries in the cashier '
                 f'({100 * cov["with"] / cov["all"]:.0f}%) have summaries and hand histories. The other {cov["all"] - cov["with"]} '
                 f'(net {money(cov["net_without"])}) were played with no tracker files, so the analysis below is about the '
                 f'tournaments it can see. The bottom-line figures above include everything.</p>')
    P.append('<p class="note">The cashier is the money source of truth: it also covers tournaments with no summary file and counts '
             'ticket entries as no cash spent. The summaries give finishing places, which is what the rest of this page uses.</p>')

    # 3. the 10-15 bb check (built here, placed after "where the money went")
    i_drill = len(P)
    P.append("<h2>3 · Checked: folding at 10–15 bb</h2>")
    P.append("<p>Around 15 bb you switch to jam-or-fold, so you fold more often than with deeper stacks. A hand-by-hand check "
             "(notebook 06) found that's <b>mostly correct</b>. In the four most common blind-vs-steal spots, none of your folds were "
             "hands an unexploitable jam chart would play. Your jams were mostly profitable. What's left: about ten big-blind "
             "defends (any ace, and suited or connected hands, against late opens), plus extra jams from the blinds that would "
             "work while your image stays tight. Total: under 0.1 bb per spot.</p>")
    P.append("<table><tr><th>facing one normal open</th>" + "".join(f"<th>{html.escape(d)}</th>" for d in DEPTH_LABELS) + "</tr>")
    for seat in SEATS:
        cells = []
        for d in DEPTH_LABELS:
            g = vo[(vo.hero_position == seat) & (vo.depth == d)]
            cls = ' class="up"' if d == "10-15 bb" else ""
            cells.append(f"<td{cls}>{rate(g.action, 'fold'):.0f}% <span class='muted'>({len(g)})</span></td>" if len(g) else "<td>–</td>")
        P.append(f"<tr><td>{seat} folds</td>{''.join(cells)}</tr>")
    P.append("</table>")
    mix = lambda g: f"fold {rate(g.action, 'fold'):.0f}% · call {rate(g.action, 'call'):.0f}% · raise/jam {rate(g.action, 'raise'):.0f}%"
    P.append(f'<p class="note">Big blind vs one open: at 10–15 bb {mix(bb_mid)}; at 15–40 bb {mix(bb_deep)}. '
             f'All seats: {all_mid:.0f}% folds at 10–15 bb vs {all_deep:.0f}% at 15–40 bb. Numbers in brackets are spots. '
             f'Open jams are left out: they are a call-off decision, and you face them far more when short '
             f'({100 * jam_share.get("10-15 bb", 0):.0f}% of opens at 10–15 bb vs {100 * jam_share.get("40 bb+", 0):.0f}% at 40 bb+).</p>')
    sb = first[(first.hero_position == "SB") & (first.facing == "unopened")]
    P.append(f'<p class="note">Small blind when folded to you: fold {rate(sb[sb.depth == "10-15 bb"].action, "fold"):.0f}% at 10–15 bb vs '
             f'{rate(sb[sb.depth.isin(["15-25 bb", "25-40 bb", "40 bb+"])].action, "fold"):.0f}% at 15 bb+.</p>')

    by_band = vo[vo.depth == "10-15 bb"].groupby("band").action.apply(lambda s: (rate(s, "fold"), len(s)))
    P.append("<p class='note'>By buy-in: " + ", ".join(
        f"{b}: {v[0]:.0f}% folds ({v[1]} spots)" for b, v in by_band.items()) + " at 10–15 bb facing a normal open.</p>")

    # examples
    ex = bb_mid[bb_mid.action == "fold"].assign(score=lambda d: d.hero_hand_class.map(continue_score))
    ex = ex.sort_values("score", ascending=False).head(3)
    others = mid[(mid.hero_position != "BB") & (mid.action == "fold")].assign(score=lambda d: d.hero_hand_class.map(continue_score))
    ex = pd.concat([ex, others.sort_values("score", ascending=False).head(1)])
    if len(ex):
        P.append("<h3>The closest calls</h3><p class='note'>The strongest hands you folded facing one normal open at 10–15 bb. "
                 "The ace-high big-blind folds are the clearest defends. Amounts are in big blinds; antes are already in the pot.</p>")
        nlx = hands.assign(stakes=hands.stakes)
        for hid in ex.hand_id:
            try:
                P.append(f"<pre>{html.escape(replay(hid, nlx, actions, players))}</pre>")
            except Exception:
                continue

    drill = P[i_drill:]
    del P[i_drill:]

    # 4. where the money went
    P.append("<h2>2 · Where the money went</h2>")
    tiers = pd.cut(t.cost, [-0.01, 0, 5, 15, 35, 60, 120, 1e9], labels=["free", "<$5", "$5–15", "$16–35", "$36–60", "$61–120", "$120+"])
    P.append("<table><tr><th>buy-in</th><th>entries</th><th>cashed</th><th>top 10%</th><th>net</th><th>ROI</th></tr>")
    for name, g in t.groupby(tiers, observed=True):
        if not len(g) or g.cost.sum() == 0:
            continue
        roi = 100 * g.net.sum() / g.cost.sum()
        P.append(f"<tr><td>{html.escape(str(name))}</td><td>{len(g)}</td><td>{100 * (g.won > 0).mean():.0f}%</td><td>{100 * (g.pct_field <= 10).mean():.0f}%</td>"
                 f"<td>{money(g.net.sum())}</td><td>{roi:+.0f}%</td></tr>")
    P.append("</table>")
    P.append(f"<p><b>$61+ is mostly variance, with two things you control.</b> You reach the top 10% just as often at $61+ "
             f"({100 * (hi.pct_field <= 10).mean():.1f}%) as at $5–60 ({100 * (lo.pct_field <= 10).mean():.1f}%), but you never converted one "
             f"into a big payday: your largest $61+ prize is {money(hi.won.max())}. A typical $61+ prize pool is about ${pool:,.0f}, "
             f"so a single top-3 finish pays roughly ${0.10 * pool:,.0f}–{0.18 * pool:,.0f}. That's the size of the whole $61+ loss "
             f"({money(hi.net.sum())}).</p>")
    P.append(f"<ul><li><b>One month.</b> {wm_label}: {len(feb)} entries, {(feb.cost >= HIGH).sum()} of them at $61+ and "
             f"{(feb.entry_id.astype(int) > 1).sum()} re-entries, net {money(feb.net.sum())}: "
             f"{100 * feb[feb.cost >= HIGH].net.sum() / hi.net.sum():.0f}% of all $61+ losses came from this one month.</li>"
             f"<li><b>Re-entries:</b> {(t.entry_id.astype(int) > 1).sum()} of your {len(t)} entries were re-entries, costing "
             f"${t[t.entry_id.astype(int) > 1].cost.sum():,.0f} in extra buy-ins.</li></ul>")
    P.append(f'<p class="note">{len(t)} entries is a small sample for tournaments. Without your three biggest scores, ROI is '
             f'{100 * (t.net.sum() - t.nlargest(3, "won").net.sum()) / (t.cost.sum() - t.nlargest(3, "won").cost.sum()):+.0f}%. '
             f'Treat buy-in results as where the money went, not as proof of skill at each level.</p>')
    P += drill

    # 5. what to do
    P.append("<h2>4 · What to do next</h2><ol>"
             "<li><b>Set a rule for series and shots.</b> Decide in advance how many $61+ entries and re-entries a month gets, "
             f"as a share of your tournament bankroll. {wm_label} had no ceiling.</li>"
             "<li><b>Keep the base at $5–60.</b> That's where your results are strong. Take shots above it on purpose, not by drift.</li>"
             "<li><b>Small fix at 10–15 bb.</b> Defend the big blind with any ace and with suited or connected hands against late "
             "opens, and learn the four blind-vs-steal jam charts in notebook 06. Don't add jams against early-position opens.</li></ol>")
    t["year"] = t.start_utc.str[:4]
    years = sorted(t.year.unique())
    yr = t.groupby("year")
    lines = {
        f"entries at ${HIGH}+ (share of spend)": yr.apply(lambda g: f"{(g.cost >= HIGH).sum()} ({100 * g[g.cost >= HIGH].cost.sum() / max(g.cost.sum(), 1):.0f}%)", include_groups=False),
        "re-entries (share of entries)": yr.apply(lambda g: f"{(g.entry_id.astype(int) > 1).sum()} ({100 * (g.entry_id.astype(int) > 1).mean():.0f}%)", include_groups=False),
        "worst month (net)": yr.apply(lambda g: money(g.groupby(g.start_utc.str[:7]).net.sum().min()), include_groups=False),
    }
    bbm = bb_mid.assign(y=bb_mid.played_at_utc.str[:4]).groupby("y").action.apply(lambda s: f"{rate(s, 'fold'):.0f}% ({len(s)})")
    rows = "".join(f"<tr><td>{k}</td>" + "".join(f"<td>{v.get(y, '–')}</td>" for y in years) + "</tr>" for k, v in lines.items())
    rows += "<tr><td>big blind folds vs one open at 10–15 bb</td>" + "".join(f"<td>{bbm.get(y, '–')}</td>" for y in years) + "</tr>"
    P.append("<h3>Numbers to watch</h3><table><tr><th></th>" + "".join(f"<th>{y}</th>" for y in years) + "</tr>" + rows +
             "</table><p class='note'>The first three are where the money is: keep $61+ spend and re-entries inside the limits you set. "
             "For the last one, some extra folding when short is correct, so the goal isn't your deep-stack level. It's to stop folding "
             "aces and suited or connected hands in the big blind against late opens. Recomputed every time this page is built.</p>")

    # 6. notes
    P.append("<h2>Notes</h2><p class='note'>Hands: ACR tournament hand histories, parsed by the same parser and money check as cash "
             f"({len(hands):,} hands that pass). Stack depth is your stack in big blinds at the start of the hand. "
             "'Facing one normal open' is your first decision when one player has raised before you and that raise was not "
             "all-in (open jams are a separate, call-off decision). Results: ACR's tournament "
             "summaries (finishes, prizes, tickets); buy-ins from summary file names. Promotions and the true total: the cashier "
             "ledger. 'All-in or Fold' format hands are excluded. Bounties are counted within the summary prize. "
             f"Generated {datetime.now():%Y-%m-%d %H:%M}.</p>")

    out_dir = DATA / "reports" / "tournaments"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "tournament_review.html"
    out.write_text(f"<!doctype html><html><head><meta charset='utf-8'><title>Tournament review</title>"
                   f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>", encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Tournament review page")
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    if not tourney.paths(DATA)["db"].exists():
        raise SystemExit("No tournament database yet. Run: python -m pokerlab tourney \"C:\\HM3Archive\"")
    out = build_page(*load())
    print(f"tournament review written: {out}")
    if not a.no_open:
        os.startfile(out)


if __name__ == "__main__":
    main()
