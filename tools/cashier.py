"""Cashier ledger: imports saved ACR cashier pages and reconciles them against your hand histories.

    python tools\\cashier.py        import any new pages from data\\cashier\\, then reconcile and print a summary

How to add cashier data
  Easiest: in ACR's cashier, export the Financial History to Excel. The "Financial History_<date>.xlsx" file it
  saves to Downloads is picked up automatically (whole history in one file). A saved transaction-history web
  page (.html) or an export placed in data\\cashier\\ works too. Overlapping files are fine: transactions are keyed by ACR's
  transaction ID, so nothing is ever counted twice.

Audit trail (data\\ledger\\)
  ledger.sqlite             the permanent cashier ledger. Rows can only be added: the database itself
                            refuses updates and deletes (triggers), so history can't be quietly changed.
  sources\\                  read-only copy of every page imported, named by its SHA-256 fingerprint
  import_log (table)        every import: when, which file, its fingerprint, rows added, conflicts
  conflicts (table)         a transaction ID seen again with different values (never overwritten)
  cashier_transactions.csv  the ledger as a spreadsheet
  reconciliation.csv        every cash-game table session: cashier result vs hand-history result

Makes no network connections. Original files are only read.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import stat
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
INBOX = DATA / "cashier"
DOWNLOADS = Path.home() / "Downloads"    # also checked for ACR's "Financial History_<date>.xlsx" exports
EXPORT_GLOB = "Financial History_*"
LEDGER_DIR = DATA / "ledger"
LEDGER_DB = LEDGER_DIR / "ledger.sqlite"
SOURCES = LEDGER_DIR / "sources"
EXPECTED_HEADER = ["TRANSACTION ID", "CATEGORY", "METHOD", "DESCRIPTION", "DATE", "MONEY IN", "MONEY OUT", "BALANCE"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS cashier_tx (
    transaction_id TEXT PRIMARY KEY,
    occurred_local TEXT NOT NULL,          -- as shown by ACR (your local time), ISO format
    category TEXT, method TEXT, description TEXT,
    money_in REAL, money_out REAL, balance REAL,
    table_id TEXT, table_name TEXT, stakes TEXT, session_id TEXT,
    source_sha256 TEXT NOT NULL,           -- the page this row was first imported from
    first_imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT NOT NULL, source_name TEXT, source_path TEXT, sha256 TEXT,
    rows_in_file INTEGER, rows_added INTEGER, rows_conflicting INTEGER, note TEXT
);
CREATE TABLE IF NOT EXISTS conflicts (
    transaction_id TEXT, seen_at TEXT, source_sha256 TEXT, field TEXT, ledger_value TEXT, new_value TEXT
);
CREATE TRIGGER IF NOT EXISTS cashier_tx_no_update BEFORE UPDATE ON cashier_tx
    BEGIN SELECT RAISE(ABORT, 'cashier_tx is append-only'); END;
CREATE TRIGGER IF NOT EXISTS cashier_tx_no_delete BEFORE DELETE ON cashier_tx
    BEGIN SELECT RAISE(ABORT, 'cashier_tx is append-only'); END;
CREATE TRIGGER IF NOT EXISTS import_log_no_update BEFORE UPDATE ON import_log
    BEGIN SELECT RAISE(ABORT, 'import_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS import_log_no_delete BEFORE DELETE ON import_log
    BEGIN SELECT RAISE(ABORT, 'import_log is append-only'); END;
"""
COMPARE = ["occurred_local", "category", "method", "description", "money_in", "money_out", "balance"]


# --------------------------------------------------------------------------- time
def to_local(ts):
    """UTC timestamp(s) -> naive local time, using the daylight-saving rule in force on each date
    (a fixed 'current offset' would put summer hands an hour off)."""
    conv = lambda t: t.to_pydatetime().astimezone().replace(tzinfo=None)
    if isinstance(ts, pd.Series):
        return pd.to_datetime(ts.map(conv))
    return pd.Timestamp(conv(ts))


# --------------------------------------------------------------------------- parsing
class _Rows(HTMLParser):
    def __init__(self):
        super().__init__(); self.rows, self.cur, self.cell, self.depth = [], None, None, 0
    def handle_starttag(self, tag, a):
        if tag == "table": self.depth += 1
        if self.depth and tag == "tr": self.cur = []
        if self.cur is not None and tag in ("td", "th"): self.cell = []
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.cur is not None:
            self.cur.append(" ".join("".join(self.cell).split())); self.cell = None
        if tag == "tr" and self.cur is not None:
            self.rows.append(self.cur); self.cur = None
        if tag == "table": self.depth -= 1
    def handle_data(self, d):
        if self.cell is not None: self.cell.append(d)


def parse_page(path: Path) -> pd.DataFrame:
    p = _Rows()
    p.feed(path.read_text(encoding="utf-8", errors="replace"))
    hdr_i = next((i for i, r in enumerate(p.rows) if r[:8] == EXPECTED_HEADER), None)
    if hdr_i is None:
        raise ValueError("no ACR transaction table found (expected columns: " + ", ".join(EXPECTED_HEADER) + ")")
    body = [r for r in p.rows[hdr_i + 1:] if len(r) == 8 and r[0].isdigit()]
    df = pd.DataFrame(body, columns=["transaction_id", "category", "method", "description", "date", "money_in", "money_out", "balance"])
    for c in ("money_in", "money_out", "balance"):
        df[c] = df[c].str.replace(r"[$,]", "", regex=True).astype(float)
    df["occurred_local"] = pd.to_datetime(df.date, format="%H:%M:%S %m-%d-%Y").dt.strftime("%Y-%m-%d %H:%M:%S")
    return _derive(df)


EXPORT_HEADER = ["Transaction ID", "Payment Category", "Payment Method", "Description", "Date", "Money In", "Money Out", "Balance"]


def parse_export(path: Path) -> pd.DataFrame:
    """ACR cashier 'Financial History' export (.xlsx, or the same columns as .csv): the whole history in one file.
    Same fields as the web page; only the date is written year-first ('10:30:42 2026-11-30')."""
    raw = (pd.read_excel(path, dtype=str) if path.suffix.lower() == ".xlsx" else pd.read_csv(path, dtype=str))
    if list(raw.columns[:8]) != EXPORT_HEADER:
        raise ValueError("not an ACR Financial History export (expected columns: " + ", ".join(EXPORT_HEADER) + ")")
    df = raw.iloc[:, :8].copy()
    df.columns = ["transaction_id", "category", "method", "description", "date", "money_in", "money_out", "balance"]
    df = df[df.transaction_id.str.fullmatch(r"\d+", na=False)].copy()
    for c in ("money_in", "money_out", "balance"):
        df[c] = df[c].str.replace(r"[$,]", "", regex=True).astype(float)
    df["description"] = df.description.fillna("")
    df["occurred_local"] = pd.to_datetime(df.date, format="%H:%M:%S %Y-%m-%d").dt.strftime("%Y-%m-%d %H:%M:%S")
    return _derive(df)


DESC_GAME = r" [A-Z0-9]{2,5} "     # game code before the stakes: HL (hold'em), OM (Omaha), 5OHL, ...


def table_from(desc: pd.Series) -> pd.Series:
    return desc.str.extract(r"TID:\d+ \d+ (.+?)" + DESC_GAME + r"\d+(?:\.\d+)?/\d")[0]


def stakes_from(desc: pd.Series) -> pd.Series:
    """'... Quinter HL 5/10 SessionId:..' -> '5.00/10.00', the same format as the hand database
    (ACR writes 5/10, 0.5/1, 0.1/0.25 or 0.02/0.05 here)."""
    s = desc.str.extract(DESC_GAME + r"(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)\b")
    out = s[0].astype(float).map("{:.2f}".format) + "/" + s[1].astype(float).map("{:.2f}".format)
    return out.where(s[0].notna())


def _derive(df: pd.DataFrame) -> pd.DataFrame:
    """Table ID, table name, stakes and session ID from a cash-game description."""
    tid = df.description.str.extract(r"TID:(\d+) (\d+) ")
    df["table_id"] = (tid[0] + " " + tid[1]).where(tid[0].notna())
    df["table_name"] = table_from(df.description)
    df["stakes"] = stakes_from(df.description)
    df["session_id"] = df.description.str.extract(r"SessionId:(\d+)")[0]
    return df.drop(columns="date")


# --------------------------------------------------------------------------- ledger
def connect() -> sqlite3.Connection:
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(LEDGER_DB)
    con.executescript(SCHEMA)
    return con


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def import_pages(verbose: bool = True) -> dict:
    """Import every new cashier page in data\\cashier\\. Returns counts."""
    INBOX.mkdir(parents=True, exist_ok=True)
    SOURCES.mkdir(parents=True, exist_ok=True)
    con = connect()
    seen = {r[0] for r in con.execute("SELECT sha256 FROM import_log WHERE sha256 IS NOT NULL")}
    totals = {"pages": 0, "added": 0, "conflicts": 0, "errors": 0}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pages = [p for p in INBOX.iterdir() if p.is_file() and p.suffix.lower() in (".html", ".htm", ".xlsx", ".csv")]
    if DOWNLOADS.is_dir():               # ACR exports saved straight to Downloads (only read, never moved)
        pages += [p for p in DOWNLOADS.glob(EXPORT_GLOB) if p.suffix.lower() in (".xlsx", ".csv")]
    for page in sorted(pages, key=lambda p: p.stat().st_mtime):
        digest = _sha(page)
        if digest in seen:
            continue
        try:
            df = parse_export(page) if page.suffix.lower() in (".xlsx", ".csv") else parse_page(page)
        except ValueError as e:
            con.execute("INSERT INTO import_log (run_at, source_name, source_path, sha256, rows_in_file, rows_added, rows_conflicting, note) "
                        "VALUES (?,?,?,?,0,0,0,?)", (now, page.name, str(page), None, f"not imported: {e}"))
            con.commit(); totals["errors"] += 1
            if verbose: print(f"cashier: skipped {page.name}: {e}")
            continue
        vault = SOURCES / f"{digest[:16]}__{page.name}"
        if not vault.exists():
            shutil.copy2(page, vault)
            os.chmod(vault, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        existing = pd.read_sql("SELECT * FROM cashier_tx", con).set_index("transaction_id")
        added = conflicts = 0
        for _, r in df.iterrows():
            if r.transaction_id in existing.index:
                old = existing.loc[r.transaction_id]
                for f in COMPARE:
                    a, b = old[f], r[f]
                    same = abs(float(a) - float(b)) < 0.005 if isinstance(b, float) else str(a) == str(b)
                    if not same:
                        con.execute("INSERT INTO conflicts VALUES (?,?,?,?,?,?)", (r.transaction_id, now, digest, f, str(a), str(b)))
                        conflicts += 1
                continue
            con.execute("INSERT INTO cashier_tx VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (r.transaction_id, r.occurred_local, r.category, r.method, r.description, r.money_in, r.money_out,
                         r.balance, r.table_id, r.table_name, r.stakes, r.session_id, digest, now))
            added += 1
        con.execute("INSERT INTO import_log (run_at, source_name, source_path, sha256, rows_in_file, rows_added, rows_conflicting, note) "
                    "VALUES (?,?,?,?,?,?,?,?)", (now, page.name, str(page), digest, len(df), added, conflicts, None))
        con.commit()
        totals["pages"] += 1; totals["added"] += added; totals["conflicts"] += conflicts
        if verbose:
            print(f"cashier: imported {page.name}: {len(df)} rows, {added} new, {conflicts} conflicting values")
    ledger(con).to_csv(LEDGER_DIR / "cashier_transactions.csv", index=False)
    con.close()
    return totals


def ledger(con: sqlite3.Connection | None = None) -> pd.DataFrame:
    own = con is None
    con = con or connect()
    df = pd.read_sql("SELECT * FROM cashier_tx ORDER BY occurred_local, CAST(transaction_id AS INTEGER)", con)
    if own:
        con.close()
    # re-derive stakes on read (the stored column is append-only and older rows used a narrower pattern)
    d = df.description.fillna("")
    df["stakes"] = stakes_from(d)
    df["table_name"] = table_from(d).fillna(df.table_name)
    return df


def balance_gaps(tx: pd.DataFrame) -> pd.DataFrame:
    """Places where a balance doesn't follow from the previous one: transactions are missing in between."""
    t = tx.copy()
    t["expected"] = t.balance.shift() + t.money_in - t.money_out
    gaps = t[(t.expected - t.balance).abs() > 0.005].iloc[1:] if len(t) > 1 else t.iloc[0:0]
    return gaps[["transaction_id", "occurred_local", "category", "money_in", "money_out", "balance", "expected"]]


def account_summary(tx: pd.DataFrame) -> dict:
    if not len(tx):
        return {}
    last = tx.iloc[-1]
    return {
        "from": tx.occurred_local.iloc[0], "to": last.occurred_local, "transactions": len(tx),
        "balance": float(last.balance),
        "deposits": float(tx.loc[tx.category == "Deposit", "money_in"].sum()),
        "withdrawals": float(tx.loc[tx.category == "Payout", "money_out"].sum()),
        "gaps": len(balance_gaps(tx)),
    }


# --------------------------------------------------------------------------- reconciliation
def _hand_tables(hands: pd.DataFrame) -> pd.Series:
    """Table name for each hand, read from the line after its header in the stored copy of its file."""
    con = sqlite3.connect(DATA / "lab.sqlite")
    files = pd.read_sql("SELECT file_id, stored_name FROM source_files", con).set_index("file_id").stored_name
    con.close()
    names = {}
    for fid, g in hands.groupby("file_id"):
        lines = (DATA / "raw" / files[fid]).read_text(encoding="utf-8-sig", errors="replace").splitlines()
        for hid, start in zip(g.hand_id, g.start_line):
            line = lines[int(start)] if int(start) < len(lines) else ""
            m = re.match(r"(.+?) \d+-max", line)
            names[hid] = m.group(1).strip() if m else None
    return hands.hand_id.map(names)


def reconcile(allh: pd.DataFrame, tx: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per cash-game table session in the cashier ledger, with the hand-history result beside it.

    status
      match       cashier and hands agree to the cent
      explained   the cashier shows exactly one blind more lost than the hands: a blind you posted on a hand
                  you left before being dealt (ACR doesn't write that hand to your history)
      no_hands    no hand histories at all for this table session (played on another computer, or with no
                  tracker running; those files are gone). The cashier is the only record. Nothing to act on.
      CHECK       anything else: look at this one
    """
    tx = ledger() if tx is None else tx
    cg = tx[tx.category == "Cash Games"].copy()
    if not len(cg):
        return pd.DataFrame()
    cg["when"] = pd.to_datetime(cg.occurred_local)
    ts = cg.groupby("session_id").agg(table=("table_name", "first"), table_id=("table_id", "first"), stakes=("stakes", "first"),
                                      start=("when", "min"), end=("when", "max"),
                                      bought_in=("money_out", "sum"), cashed_out=("money_in", "sum")).reset_index()
    ts["cashier_net"] = (ts.cashed_out - ts.bought_in).round(2)

    h = allh.copy()
    h["local"] = to_local(h.played_at_utc)
    lo, hi = ts.start.min() - pd.Timedelta(minutes=5), ts.end.max() + pd.Timedelta(minutes=5)
    h = h[(h.local >= lo) & (h.local <= hi)].copy()
    h["table"] = _hand_tables(h) if len(h) else None

    out = []
    grace = pd.Timedelta(minutes=1)
    for _, r in ts.iterrows():
        m = h[(h.table == r.table) & (h.stakes == r.stakes) & (h.local >= r.start - grace) & (h.local <= r.end + grace)]
        hand_net = round(float(m.hero_net.sum()), 2)
        diff = round(r.cashier_net - hand_net, 2)
        sb, bb = (float(x) for x in r.stakes.split("/")) if isinstance(r.stakes, str) else (0, 0)
        if abs(diff) < 0.005:
            status = "match"
        elif any(abs(-diff - b) < 0.005 for b in (sb, bb, sb + bb)):
            status = "explained"
        elif not len(m):
            status = "no_hands"
        else:
            status = "CHECK"
        out.append({"session_id": r.session_id, "table": r.table, "stakes": r.stakes, "sat_down": r.start, "left": r.end,
                    "bought_in": round(r.bought_in, 2), "cashed_out": round(r.cashed_out, 2), "cashier_net": r.cashier_net,
                    "hands": len(m), "hand_net": hand_net, "difference": diff, "status": status,
                    "first_hand": m.hand_id.min() if len(m) else None, "last_hand": m.hand_id.max() if len(m) else None})
    rec = pd.DataFrame(out).sort_values("sat_down").reset_index(drop=True)
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    rec.to_csv(LEDGER_DIR / "reconciliation.csv", index=False)
    return rec


# --------------------------------------------------------------------------- CLI
def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import session_review as sr
    t = import_pages()
    if not t["pages"]:
        print("cashier: no new pages in", INBOX)
    tx = ledger()
    if not len(tx):
        print("cashier ledger is empty. Save an ACR cashier page into", INBOX)
        return
    a = account_summary(tx)
    print(f"ledger: {a['transactions']} transactions, {a['from']} to {a['to']}; balance ${a['balance']:.2f}; "
          f"deposits ${a['deposits']:.2f}; withdrawals ${a['withdrawals']:.2f}; balance gaps {a['gaps']}")
    allh, *_ = sr.load()
    rec = reconcile(allh, tx)
    print(rec[["sat_down", "table", "stakes", "hands", "cashier_net", "hand_net", "difference", "status"]].to_string(index=False))
    print(f"\n{(rec.status == 'match').sum()} match, {(rec.status == 'explained').sum()} explained, "
          f"{(rec.status == 'no_hands').sum()} with no hand history, "
          f"{(rec.status == 'CHECK').sum()} to check. Saved: {LEDGER_DIR / 'reconciliation.csv'}")
    print("\n" + yearly_cash(tx, allh).to_string(index=False))


CASH_CATEGORIES = ("Cash Games", "Blitz Poker")


def yearly_cash(tx: pd.DataFrame, allh: pd.DataFrame) -> pd.DataFrame:
    """Cash results per year (local time): the cashier (complete: every table session, every computer) next to
    the hand database (only sessions whose hand histories still exist). Cash Games + Blitz, all game types."""
    c = tx[tx.category.isin(CASH_CATEGORIES)].copy()
    c["year"] = c.occurred_local.str[:4].astype(int)
    cy = c.groupby("year").apply(lambda g: g.money_in.sum() - g.money_out.sum(), include_groups=False).rename("cashier_net")
    h = allh.assign(year=to_local(allh.played_at_utc).dt.year)
    hy = h.groupby("year").agg(hand_history_net=("hero_net", "sum"), hands=("hand_id", "size"))
    rec_path = LEDGER_DIR / "reconciliation.csv"
    if rec_path.exists():
        rec = pd.read_csv(rec_path, parse_dates=["sat_down"])
        nh = rec[rec.status == "no_hands"].groupby(rec.sat_down.dt.year).size().rename("sessions_without_hands")
    else:
        nh = pd.Series(dtype=int, name="sessions_without_hands")
    first = c.occurred_local.min()[:10]
    out = pd.concat([cy, hy, nh], axis=1).fillna(0).sort_index()
    out = out[out.index >= int(first[:4])]          # the cashier only knows years it has data for
    out["not_in_hand_history"] = out.cashier_net - out.hand_history_net
    out = out.reset_index(names="year").round(2)
    out[["hands", "sessions_without_hands"]] = out[["hands", "sessions_without_hands"]].astype(int)
    return out[["year", "cashier_net", "hand_history_net", "not_in_hand_history", "hands", "sessions_without_hands"]]


if __name__ == "__main__":
    main()
