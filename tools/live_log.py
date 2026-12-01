"""Live session log: record live cash sessions and see your real live hourly, its uncertainty and risk of ruin.

    python tools\\live_log.py add            log a session (asks one question at a time), then open the live review
    python tools\\live_log.py list           show every logged session with its ID
    python tools\\live_log.py fix 7          correct session 7 (the old version is kept, marked as replaced)
    python tools\\live_log.py void 7         remove session 7 from the stats (kept in the log, marked void)
    python tools\\live_log.py report         rebuild data\\reports\\live\\live_review.html and open it
    python tools\\live_log.py report --bankroll 1500    also show risk of ruin for this bankroll

`add` and `fix` also take every answer as an option, so nothing is asked:
    python tools\\live_log.py add --date 2026-11-30 --venue "Casino" --stakes 1/2 --buy-in 300 --cash-out 515 --hours 4.5

What to enter
  buy-in     everything you put on the table, rebuys and add-ons included
  cash-out   what you left the table with
  hours      time at the table: 4.5, 4:30 or 19:30-00:00 all work
  expenses   optional: tips, travel, food. Kept apart, so the page shows both your poker win rate and what you took home.
  --from-memory  for past sessions you're reconstructing. They are shown, but kept out of the win rate:
                 remembered results lean towards the wins.

Audit trail (data\\live\\)
  live.sqlite        every entry ever made. The database refuses updates and deletes (triggers): a fix or a void is a
                     new row pointing at the one it replaces, so the history can't be quietly changed.
  live_sessions.csv  the current sessions as a spreadsheet

Money is stored in integer cents. No network connections.
"""
from __future__ import annotations

import argparse
import base64
import csv
import html
import io
import math
import os
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from session_review import CSS, money                                  # noqa: E402

DATA = ROOT / "data"
ASSUMED_SD_BB = 30          # bb per sqrt(hour): a common rule of thumb for live NLHE, used until there are enough sessions
MIN_SESSIONS_FOR_SD = 10
RISK_BUYINS = [10, 20, 30, 50]

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entered_at TEXT NOT NULL,
    played_on TEXT NOT NULL,                 -- YYYY-MM-DD
    venue TEXT, game TEXT NOT NULL, stakes TEXT NOT NULL,
    bb REAL NOT NULL,                        -- big blind in dollars, from the stakes
    buy_in_cents INTEGER NOT NULL, cash_out_cents INTEGER NOT NULL,
    hours REAL NOT NULL CHECK (hours > 0),
    expenses_cents INTEGER NOT NULL DEFAULT 0,
    from_memory INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    replaces INTEGER REFERENCES entries(id), -- a fix or void points at the entry it supersedes
    voided INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
    BEGIN SELECT RAISE(ABORT, 'entries is append-only: use fix or void'); END;
CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
    BEGIN SELECT RAISE(ABORT, 'entries is append-only: use fix or void'); END;
CREATE VIEW IF NOT EXISTS current_sessions AS
    SELECT e.* FROM entries e
    WHERE e.voided = 0 AND NOT EXISTS (SELECT 1 FROM entries x WHERE x.replaces = e.id);
"""
FIELDS = ["played_on", "venue", "game", "stakes", "buy_in_cents", "cash_out_cents", "hours", "expenses_cents",
          "from_memory", "notes"]


# --------------------------------------------------------------------------- storage
def connect(data: Path) -> sqlite3.Connection:
    (data / "live").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data / "live" / "live.sqlite")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def current(con) -> pd.DataFrame:
    df = pd.read_sql_query("SELECT * FROM current_sessions ORDER BY played_on, id", con)
    if len(df):
        df["net"] = (df.cash_out_cents - df.buy_in_cents) / 100
        df["expenses"] = df.expenses_cents / 100
        df["take_home"] = df.net - df.expenses
        df["net_bb"] = df.net / df.bb
    return df


def get_current(con, sid: int):
    row = con.execute("SELECT * FROM current_sessions WHERE id = ?", (sid,)).fetchone()
    if row is None:
        newer = con.execute("SELECT id FROM entries WHERE replaces = ?", (sid,)).fetchone()
        hint = f" It was replaced by #{newer['id']}." if newer else ""
        raise SystemExit(f"No current session #{sid}.{hint} See: python tools\\live_log.py list")
    return dict(row)


def insert(con, rec: dict, replaces=None, voided=0) -> int:
    cur = con.execute(
        "INSERT INTO entries (entered_at, played_on, venue, game, stakes, bb, buy_in_cents, cash_out_cents, hours, "
        "expenses_cents, from_memory, notes, replaces, voided) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), rec["played_on"], rec["venue"], rec["game"], rec["stakes"],
         parse_bb(rec["stakes"]), rec["buy_in_cents"], rec["cash_out_cents"], rec["hours"], rec["expenses_cents"],
         int(rec["from_memory"]), rec["notes"], replaces, voided))
    con.commit()
    return cur.lastrowid


def export_csv(con, data: Path) -> None:
    df = current(con)
    out = data / "live" / "live_sessions.csv"
    cols = ["id", "played_on", "venue", "game", "stakes", "hours", "buy_in_cents", "cash_out_cents", "expenses_cents",
            "from_memory", "notes"]
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "date", "venue", "game", "stakes", "hours", "buy_in", "cash_out", "net", "expenses",
                    "from_memory", "notes"])
        for r in (df[cols].itertuples(index=False) if len(df) else []):
            w.writerow([r.id, r.played_on, r.venue, r.game, r.stakes, r.hours, f"{r.buy_in_cents / 100:.2f}",
                        f"{r.cash_out_cents / 100:.2f}", f"{(r.cash_out_cents - r.buy_in_cents) / 100:.2f}",
                        f"{r.expenses_cents / 100:.2f}", r.from_memory, r.notes or ""])


# --------------------------------------------------------------------------- parsing input
def parse_money(s) -> int:
    t = str(s).strip().replace("$", "").replace(",", "")
    if not re.fullmatch(r"\d+(\.\d{1,2})?", t):
        raise ValueError(f"not an amount: {s!r} (examples: 300, 1,250.50)")
    return round(float(t) * 100)


def parse_hours(s) -> float:
    t = str(s).strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", t)
    if m:
        a = int(m[1]) * 60 + int(m[2])
        b = int(m[3]) * 60 + int(m[4])
        mins = (b - a) % (24 * 60)              # past midnight is fine
    elif re.fullmatch(r"\d{1,2}:\d{2}", t):
        h, mi = t.split(":")
        mins = int(h) * 60 + int(mi)
    elif re.fullmatch(r"\d+(\.\d+)?", t):
        mins = float(t) * 60
    else:
        raise ValueError(f"not a duration: {s!r} (examples: 4.5, 4:30, 19:30-00:00)")
    if mins <= 0 or mins > 48 * 60:
        raise ValueError(f"duration out of range: {s!r}")
    return round(mins / 60, 2)


def parse_stakes(s) -> str:
    t = str(s).strip().replace("$", "").replace(" ", "")
    if not re.fullmatch(r"\d+(\.\d+)?(/\d+(\.\d+)?){1,2}", t):
        raise ValueError(f"not stakes: {s!r} (examples: 1/2, 1/3, 2/5, 1/2/5)")
    return t


def parse_bb(stakes: str) -> float:
    parts = [float(p) for p in stakes.split("/")]
    return parts[1]                               # 1/2/5 (straddle game) still has a $2 big blind


def parse_date(s) -> str:
    t = str(s).strip().lower()
    if t in ("", "today"):
        return date.today().isoformat()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"):
        try:
            return datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"not a date: {s!r} (examples: today, 2026-11-30, 11/30/2026)")


def ask(prompt, parse, default=None):
    """One question; Enter keeps the default. Re-asks until the answer parses."""
    while True:
        shown = f" [{default}]" if default not in (None, "") else ""
        try:
            raw = input(f"  {prompt}{shown}: ").lstrip("﻿").strip()
        except EOFError:
            raise SystemExit("\nNothing saved.")
        if raw == "" and default is not None:
            raw = str(default)
        try:
            return parse(raw)
        except ValueError as e:
            print(f"    {e}")


def collect(a, base: dict) -> dict:
    """Fill a record from command-line options; ask for anything not given (unless --yes, which uses the defaults)."""
    interactive = not a.yes
    def get(opt, prompt, parse, default):
        v = getattr(a, opt, None)
        if v is not None:
            try:
                return parse(v)
            except ValueError as e:
                raise SystemExit(f"--{opt.replace('_', '-')}: {e}")
        if interactive:
            return ask(prompt, parse, default)
        if default is None:
            raise SystemExit(f"--{opt.replace('_', '-')} is required with --yes")
        return parse(default)

    fmt = lambda c: None if c is None else f"{c / 100:.2f}"
    rec = {
        "played_on": get("date", "Date", parse_date, base.get("played_on", "today")),
        "venue": get("venue", "Where (casino / home game)", str.strip, base.get("venue", "")),
        "game": get("game", "Game", lambda s: s.strip().upper() or "NLHE", base.get("game", "NLHE")),
        "stakes": get("stakes", "Stakes (e.g. 1/2, 1/3, 2/5)", parse_stakes, base.get("stakes")),
        "buy_in_cents": get("buy_in", "Total buy-in incl. rebuys ($)", parse_money, fmt(base.get("buy_in_cents"))),
        "cash_out_cents": get("cash_out", "Cash-out ($)", parse_money, fmt(base.get("cash_out_cents"))),
        "hours": get("hours", "Hours played (4.5, 4:30 or 19:30-00:00)", parse_hours, base.get("hours")),
        "expenses_cents": get("expenses", "Tips/travel/food, optional ($)", parse_money, fmt(base.get("expenses_cents", 0))),
        "notes": get("notes", "Notes, optional", str.strip, base.get("notes") or ""),
    }
    rec["from_memory"] = 1 if a.from_memory else int(base.get("from_memory", 0))
    return rec


def describe(rec: dict) -> str:
    net = (rec["cash_out_cents"] - rec["buy_in_cents"]) / 100
    bb = parse_bb(rec["stakes"])
    sign = lambda x: "+" if x >= 0 else "-"
    per_h = net / rec["hours"]
    s = (f"{rec['played_on']}  {rec['venue'] or '-'}  {rec['game']} {rec['stakes']}  {rec['hours']:g} h  "
         f"in ${rec['buy_in_cents'] / 100:,.2f}  out ${rec['cash_out_cents'] / 100:,.2f}  "
         f"net {sign(net)}${abs(net):,.2f} ({net / bb:+.0f} bb, {sign(per_h)}${abs(per_h):,.2f}/h)")
    if rec["expenses_cents"]:
        s += f"  expenses ${rec['expenses_cents'] / 100:,.2f}"
    if rec["from_memory"]:
        s += "  [from memory]"
    return s


def confirm(a, text: str) -> bool:
    print("\n  " + text)
    if a.yes:
        return True
    try:
        return input("  Save this? [Y/n]: ").strip().lower() in ("", "y", "yes")
    except EOFError:
        return False


# --------------------------------------------------------------------------- statistics
def hourly_stats(df: pd.DataFrame, col: str = "net") -> dict:
    """Hour-weighted win rate in $/h, with its spread per sqrt(hour) estimated from session-to-session swings.

    Each session's result r_i over h_i hours has variance sd^2 * h_i, so sd^2 is estimated by
    sum((r_i - w*h_i)^2 / h_i) / (n - 1). With fewer than MIN_SESSIONS_FOR_SD sessions that estimate is too
    noisy, and an assumed live spread of ASSUMED_SD_BB bb/sqrt(h) at the main stake is used instead.
    """
    n, H = len(df), float(df.hours.sum()) if len(df) else 0.0
    if n == 0 or H == 0:
        return {"n": 0}
    r, h = df[col].astype(float), df.hours.astype(float)
    w = r.sum() / H
    main = main_stake(df)
    bb = float(df[df.stakes == main].bb.iloc[0])
    if n >= MIN_SESSIONS_FOR_SD:
        sd = math.sqrt(((r - w * h) ** 2 / h).sum() / (n - 1))
        sd_assumed = False
    else:
        sd = ASSUMED_SD_BB * bb
        sd_assumed = True
    half = 1.96 * sd / math.sqrt(H)
    need = (1.96 * sd / w) ** 2 if w > 0 else None      # hours until the 95% range clears zero at this rate
    return {"n": n, "hours": H, "net": r.sum(), "w": w, "sd": sd, "sd_assumed": sd_assumed, "lo": w - half,
            "hi": w + half, "hours_needed": need, "main": main, "bb": bb, "won_share": (r > 0).mean()}


def main_stake(df: pd.DataFrame) -> str:
    return df.groupby("stakes").hours.sum().idxmax()


def risk_of_ruin(w: float, sd: float, bankroll: float) -> float:
    """Chance of ever losing the whole bankroll at a true win rate w ($/h) and spread sd ($/sqrt h): exp(-2wB/sd^2)."""
    if w <= 0:
        return 1.0
    return math.exp(-2 * w * bankroll / sd ** 2)


def online_by_year(data: Path) -> pd.DataFrame:
    """Online cash results per year from the session reviews' sessions.csv (if it exists), for comparison."""
    p = data / "reports" / "sessions" / "sessions.csv"
    if not p.exists():
        return pd.DataFrame()
    s = pd.read_csv(p)
    s["year"] = s.date.str[:4]
    g = s.groupby("year").agg(sessions=("net_usd", "size"), hours=("minutes", lambda m: m.sum() / 60),
                              net=("net_usd", "sum"))
    g["per_hour"] = g.net / g.hours.where(g.hours > 0)
    return g


# --------------------------------------------------------------------------- page
def pct(x: float) -> str:
    if x >= 0.995:
        return "~100%"
    if x < 0.001:
        return "&lt;0.1%"
    return f"{100 * x:.1f}%" if x < 0.1 else f"{100 * x:.0f}%"


def rate(x: float) -> str:
    return f'<span class="{"pos" if x >= 0 else "neg"}">{"+" if x >= 0 else "−"}${abs(x):,.2f}/h</span>'


def chart_png(df: pd.DataFrame) -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(8.5, 2.8))
    x = [0] + df.hours.cumsum().tolist()
    ax.plot(x, [0] + df.net.cumsum().tolist(), color="#2e86c1", lw=1.6, label="poker result")
    if df.expenses.abs().sum() > 0:
        ax.plot(x, [0] + df.take_home.cumsum().tolist(), color="#888", lw=1.2, ls="--", label="after expenses")
        ax.legend(fontsize=8, frameon=False)
    ax.axhline(0, color="#888", lw=.8)
    ax.set_xlabel("hours played"); ax.set_ylabel("$"); ax.set_title("Running total (logged sessions)", fontsize=10)
    ax.grid(alpha=.25); fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png", dpi=110); plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def build_page(con, data: Path, bankroll: float | None) -> Path:
    allc = current(con)
    E = lambda s: html.escape(str(s))
    P = ["<h1>Live review</h1>"]
    out_dir = data / "reports" / "live"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "live_review.html"

    logged = allc[allc.from_memory == 0] if len(allc) else allc
    mem = allc[allc.from_memory == 1] if len(allc) else allc
    st = hourly_stats(logged) if len(logged) else {"n": 0}

    if st["n"] == 0:
        P.append("<p class='sub'>No logged sessions yet.</p><p>After your next live session, double-click "
                 "<b>Log live session.bat</b> (or run <code>python tools\\live_log.py add</code>). After 30–50 sessions "
                 "this page can tell you your real live hourly.</p>")
    else:
        P.append(f"<p class='sub'>{st['n']} logged sessions · {st['hours']:.1f} hours · "
                 f"{logged.played_on.min()} to {logged.played_on.max()}</p>")
        st_home = hourly_stats(logged, "take_home")

        # the answer
        P.append("<h2>The answer</h2>")
        if st["lo"] > 0:
            verdict = (f"<b>You're a winning live player at this sample: {rate(st['w'])}, and even the low end of the 95% "
                       f"range ({rate(st['lo'])}) is above zero.</b>")
        elif st["w"] > 0:
            verdict = (f"<b>So far you're winning {rate(st['w'])}, but {st['hours']:.0f} hours can't yet tell that apart from "
                       f"break-even: the 95% range is {rate(st['lo'])} to {rate(st['hi'])}.</b>")
            if st["hours_needed"]:
                verdict += (f" At this rate it takes about <b>{st['hours_needed']:.0f} hours</b> in total before the range "
                            f"clears zero ({max(0, st['hours_needed'] - st['hours']):.0f} more).")
        else:
            verdict = (f"<b>So far you're at {rate(st['w'])}. The 95% range is {rate(st['lo'])} to {rate(st['hi'])}</b>, so "
                       f"this sample can't separate a losing rate from a winning one yet.")
        P.append(f"<p>{verdict}</p>")
        if st["sd_assumed"]:
            P.append(f"<p class='note'>With fewer than {MIN_SESSIONS_FOR_SD} sessions the swings are assumed "
                     f"(about {ASSUMED_SD_BB} bb per √hour, a common figure for live no-limit) rather than measured. "
                     f"From session {MIN_SESSIONS_FOR_SD} on, your own swings are used.</p>")

        # bottom line
        P.append("<h2>1 · Bottom line</h2><div class='kpis'>")
        P.append(f"<div class='kpi'><b>{money(st['net'])}</b><span>poker result</span></div>")
        P.append(f"<div class='kpi'><b>{rate(st['w'])}</b><span>win rate ({st['w'] / st['bb']:+.1f} bb/h at {E(st['main'])})</span></div>")
        if logged.expenses.sum() > 0:
            P.append(f"<div class='kpi'><b>{rate(st_home['w'])}</b><span>after tips, travel, food</span></div>")
        P.append(f"<div class='kpi'><b>{100 * st['won_share']:.0f}%</b><span>winning sessions</span></div>")
        P.append(f"<div class='kpi'><b>±${st['sd']:,.0f}</b><span>typical swing per √hour{' (assumed)' if st['sd_assumed'] else ''}</span></div></div>")
        P.append(f'<img alt="running total" style="width:100%" src="data:image/png;base64,{chart_png(logged)}">')
        P.append("<p class='note'>Winning most sessions is normal for a live player and says little on its own: lots of small "
                 "wins and a few big losses can still add up to a loss. The hourly rate and its range are the numbers that count.</p>")

        # by stakes
        P.append("<h2>2 · By stakes</h2><table><tr><th>stakes</th><th>sessions</th><th>hours</th><th>result</th>"
                 "<th>$/h</th><th>bb/h</th></tr>")
        for s, g in logged.groupby("stakes"):
            P.append(f"<tr><td>{E(s)}</td><td>{len(g)}</td><td>{g.hours.sum():.1f}</td><td>{money(g.net.sum())}</td>"
                     f"<td>{rate(g.net.sum() / g.hours.sum())}</td><td>{g.net_bb.sum() / g.hours.sum():+.1f}</td></tr>")
        P.append("</table>")
        if logged.venue.fillna("").str.len().gt(0).any():
            P.append("<h3>By venue</h3><table><tr><th>venue</th><th>sessions</th><th>hours</th><th>result</th><th>$/h</th></tr>")
            for v, g in logged.groupby(logged.venue.fillna("").replace("", "–")):
                P.append(f"<tr><td>{E(v)}</td><td>{len(g)}</td><td>{g.hours.sum():.1f}</td><td>{money(g.net.sum())}</td>"
                         f"<td>{rate(g.net.sum() / g.hours.sum())}</td></tr>")
            P.append("</table>")

        # risk of ruin
        buyin = 100 * st["bb"]
        rates = [("your rate so far", st["w"]), ("half of it", st["w"] / 2), ("low end of range", st["lo"])]
        P.append(f"<h2>3 · Risk of ruin at {E(st['main'])}</h2>")
        P.append("<p>Chance of ever losing the whole bankroll, if your true win rate is…</p><table><tr><th>bankroll</th>"
                 + "".join(f"<th>{lbl}<br><span class='muted'>{'+' if w >= 0 else '−'}${abs(w):,.2f}/h</span></th>" for lbl, w in rates)
                 + "</tr>")
        rows = [(f"{b} buy-ins (${b * buyin:,.0f})", b * buyin) for b in RISK_BUYINS]
        if bankroll:
            rows.append((f"<b>yours: ${bankroll:,.0f}</b> ({bankroll / buyin:.0f} buy-ins)", bankroll))
        for lbl, B in rows:
            P.append(f"<tr><td>{lbl}</td>" + "".join(f"<td>{pct(risk_of_ruin(w, st['sd'], B))}</td>" for _, w in rates) + "</tr>")
        P.append(f"</table><p class='note'>A buy-in here is 100 big blinds (${buyin:,.0f}). If the true rate is zero or "
                 "negative, any bankroll is eventually lost, which is why the right-hand column matters while the sample "
                 "is small. Assumes you never move down; a firm move-down rule cuts the real risk a lot. "
                 "Formula: exp(−2 × win rate × bankroll ÷ swing²).</p>")

        # online comparison
        on = online_by_year(data)
        if len(on):
            P.append("<h2>4 · Live vs online cash</h2><table><tr><th></th><th>sessions</th><th>hours</th><th>result</th><th>$/h</th></tr>")
            P.append(f"<tr><td><b>live (logged)</b></td><td>{st['n']}</td><td>{st['hours']:.1f}</td><td>{money(st['net'])}</td>"
                     f"<td>{rate(st['w'])}</td></tr>")
            for y, r in on.iterrows():
                P.append(f"<tr><td>online {E(y)}</td><td>{int(r.sessions)}</td><td>{r.hours:.1f}</td><td>{money(r.net)}</td>"
                         f"<td>{rate(r.per_hour) if pd.notna(r.per_hour) else '–'}</td></tr>")
            P.append("</table><p class='note'>Online rows come from the online session reviews (sessions.csv), across all "
                     "stakes played that year. Online tournaments are on the tournament review.</p>")

    # sessions
    if len(allc):
        P.append("<h2>Sessions</h2><table><tr><th>#</th><th>date</th><th>venue</th><th>stakes</th><th>hours</th>"
                 "<th>buy-in</th><th>cash-out</th><th>result</th><th>$/h</th><th>notes</th></tr>")
        for r in allc.sort_values(["played_on", "id"], ascending=False).itertuples():
            tag = " <span class='muted'>(from memory)</span>" if r.from_memory else ""
            P.append(f"<tr><td>{r.id}</td><td>{r.played_on}{tag}</td><td>{E(r.venue or '')}</td><td>{E(r.stakes)}</td>"
                     f"<td>{r.hours:g}</td><td>${r.buy_in_cents / 100:,.0f}</td><td>${r.cash_out_cents / 100:,.0f}</td>"
                     f"<td>{money(r.net)}</td><td>{rate(r.net / r.hours)}</td><td style='text-align:left'>{E(r.notes or '')}</td></tr>")
        P.append("</table>")
    if len(mem):
        P.append(f"<p class='note'>{len(mem)} session(s) entered from memory ({mem.hours.sum():.1f} h, {money(mem.net.sum())}) "
                 "are listed but kept out of every number above: remembered results lean towards the wins.</p>")

    P.append("<h2>Notes</h2><p class='note'>Source: data\\live\\live.sqlite (append-only; fixes and voids are new rows). "
             "Win rate is total result ÷ total hours. The 95% range and the swing are estimated from how much sessions "
             f"differ from that rate, weighted by length. Generated {datetime.now():%Y-%m-%d %H:%M}.</p>")
    out.write_text(f"<!doctype html><html><head><meta charset='utf-8'><title>Live review</title>"
                   f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>", encoding="utf-8")
    return out


# --------------------------------------------------------------------------- commands
def cmd_add(con, a) -> int | None:
    last = con.execute("SELECT * FROM current_sessions ORDER BY played_on DESC, id DESC LIMIT 1").fetchone()
    base = {"played_on": "today", "game": "NLHE", "expenses_cents": 0}
    if last:
        base.update(venue=last["venue"], game=last["game"], stakes=last["stakes"])
    if not a.yes:
        print("Log a live session (Enter keeps the value in [brackets]).")
    rec = collect(a, base)
    if not confirm(a, describe(rec)):
        print("  Nothing saved.")
        return None
    sid = insert(con, rec)
    print(f"  Saved as session #{sid}.")
    return sid


def cmd_fix(con, a) -> None:
    old = get_current(con, a.id)
    if not a.yes:
        print(f"Fix session #{a.id} (Enter keeps the current value).")
    rec = collect(a, old)
    if not confirm(a, describe(rec)):
        print("  Nothing saved.")
        return
    sid = insert(con, rec, replaces=a.id)
    print(f"  Saved as session #{sid}; #{a.id} is kept in the log, marked as replaced.")


def cmd_void(con, a) -> None:
    old = get_current(con, a.id)
    if not confirm(a, "VOID  " + describe(old)):
        print("  Nothing changed.")
        return
    old["notes"] = (a.reason or "voided")
    insert(con, old, replaces=a.id, voided=1)
    print(f"  Session #{a.id} is out of the stats (still in the log).")


def cmd_list(con) -> None:
    df = current(con)
    if not len(df):
        print("No sessions logged yet.")
        return
    for r in df.itertuples():
        rec = {k: getattr(r, k) for k in FIELDS}
        print(f"#{r.id:<4} " + describe(rec) + (f"  — {r.notes}" if r.notes else ""))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Live session log and live review page")
    ap.add_argument("--data", type=Path, default=DATA, help=argparse.SUPPRESS)      # for tests
    ap.add_argument("--no-open", action="store_true", help="don't open the page")
    ap.add_argument("--bankroll", type=float, help="your live bankroll in $, for the risk-of-ruin table")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        # also accepted after the command; SUPPRESS keeps a value given before the command
        p.add_argument("--no-open", action="store_true", default=argparse.SUPPRESS, help="don't open the page")
        p.add_argument("--bankroll", type=float, default=argparse.SUPPRESS, help="your live bankroll in $")

    def answers(p):
        common(p)
        p.add_argument("--date"); p.add_argument("--venue"); p.add_argument("--game"); p.add_argument("--stakes")
        p.add_argument("--buy-in"); p.add_argument("--cash-out"); p.add_argument("--hours"); p.add_argument("--expenses")
        p.add_argument("--notes")
        p.add_argument("--from-memory", action="store_true", help="a past session reconstructed from memory")
        p.add_argument("--yes", action="store_true", help="don't ask anything; save straight away")

    answers(sub.add_parser("add", help="log a session"))
    p = sub.add_parser("fix", help="correct a session"); p.add_argument("id", type=int); answers(p)
    p = sub.add_parser("void", help="take a session out of the stats")
    p.add_argument("id", type=int); p.add_argument("--reason"); p.add_argument("--yes", action="store_true"); common(p)
    sub.add_parser("list", help="show logged sessions")
    common(sub.add_parser("report", help="build the live review page"))
    a = ap.parse_args(argv)

    con = connect(a.data)
    if a.cmd == "list":
        cmd_list(con)
        return
    if a.cmd == "add":
        if cmd_add(con, a) is None:
            return
    elif a.cmd == "fix":
        cmd_fix(con, a)
    elif a.cmd == "void":
        cmd_void(con, a)
    export_csv(con, a.data)
    out = build_page(con, a.data, a.bankroll)
    print(f"live review written: {out}")
    if not a.no_open:
        os.startfile(out)


if __name__ == "__main__":
    main()
