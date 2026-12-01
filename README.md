# Poker Data Lab

**A local-first poker tracker with an auditable money trail.** It turns raw online poker hand
histories into a clean SQLite database, reviews every session automatically, and reconciles
results against the site's own cashier records to the cent. Built to replace paid tracking
software with something I own, understand and can verify.

![Python](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-append--only%20ledger-003B57?logo=sqlite&logoColor=white)
![pandas](https://img.shields.io/badge/pandas-3.0-150458?logo=pandas&logoColor=white)
![Jupyter](https://img.shields.io/badge/Jupyter-notebooks-F37626?logo=jupyter&logoColor=white)

---

## What it does

| | |
|---|---|
| **Parses hand histories** | Winning Poker Network cash games (NLHE, PLO and more), with side pots, run-it-twice, bomb pots and all-in cash-outs. Unrecognised lines are logged, never guessed at. |
| **Checks the money on every hand** | Chips in − uncalled bets = paid out + rake + jackpot fee, in integer cents. Tested on ~13,000 real hands: every one balances. |
| **Reviews each session** | One double-click after playing produces a review page: results, time, hands per hour, rake, playing-style stats against your own baseline (with significance testing), big-pot replays and a leak watch. |
| **Keeps an audit trail** | Cashier transactions go into an append-only SQLite ledger (enforced by triggers). Every source file is stored read-only under its SHA-256 fingerprint, and every import is logged. |
| **Reconciles to the cent** | Each table session's cashier buy-in/cash-out is matched against its hand histories. Cent-level differences are explained (a blind posted on a hand you weren't dealt) or flagged. |
| **Stack check every session** | Your stack must carry over from hand to hand at each table. Missing hands are flagged automatically, with no cashier page needed. Cashier pages saved to Downloads are picked up on their own. |
| **Tournaments** | Tournament hands go through the same parser and money check, plus results, buy-ins and ROI from ACR's own summaries. Kept separate from cash. See [TOURNAMENTS_AND_STACK_CHECK.md](TOURNAMENTS_AND_STACK_CHECK.md). |
| **Live session log** | Live sessions go into their own append-only log (fixes and voids are new rows, never edits). The live review shows your hourly with its 95% range, how many more hours until it's clear of break-even, risk of ruin for your bankroll, and live vs online side by side. Sessions entered from memory are listed but kept out of the stats. |
| **Detects multi-tabling** | Works out how many tables were running at each hand and in each session (1, 2, 3, 4+), using only hand start times and table names. Checked against cashier sit-down/leave times. See [MULTI_TABLING.md](MULTI_TABLING.md). |
| **Supports analysis** | Notebooks for tendencies by position, a then-vs-now comparison, and a starting-hand deep-dive. The decision-level export is built to avoid outcome leakage for modelling. |

## How it fits together

```mermaid
flowchart LR
    A[Hand-history .txt files<br/>poker client / HM3 archive] -->|read-only copy<br/>SHA-256 vault| B[pokerlab parser]
    B --> C[(lab.sqlite<br/>hands, actions,<br/>results)]
    D[Saved cashier pages] -->|append-only import| E[(ledger.sqlite<br/>transactions,<br/>import log)]
    C --> F[session_review.py]
    E --> G[cashier.py<br/>reconciliation]
    C --> G
    G --> F
    F --> H[Session review page<br/>+ sessions.csv]
    C --> I[Jupyter notebooks]
```

## Design decisions

- **Originals are never touched.** Files are copied into a vault, fingerprinted and marked read-only. The analysis database is disposable and always rebuilt from the vault, so a parser fix means "rebuild", not "re-import".
- **Money as integer cents.** Floating point can't represent most cent values exactly, and the per-hand money check relies on exact arithmetic.
- **Replay, don't trust.** Hand histories record what happened, not the pot size or amount to call at each decision. The parser replays every action the way a dealer tracks the pot, and stores the state *before* each decision.
- **Append-only ledger.** SQLite triggers reject `UPDATE` and `DELETE` on the cashier ledger and import log. Re-imports are de-duplicated by transaction ID; a conflicting value is logged, never overwritten.
- **Crash-safe imports.** The manifest is written atomically after every file, and leftovers from an interrupted run are verified by fingerprint and recovered.
- **Privacy by design.** The database stores no screen names: you are `HERO` and opponents are `OPP` plus a seat within one hand, so the data can't be used to profile individual players. Notebook outputs are stripped by a git filter before every commit.
- **No network, minimal dependencies.** The parser uses only the Python standard library. Nothing makes network calls.

## Quick start

Requires Python 3.9+ (built on 3.14). From the project folder:

```bash
python -m pip install -r requirements.txt

# import hand histories, build the database, write the summary report
python -m pokerlab all "C:\path\to\hand histories"

# review your latest session (also imports new files and cashier pages)
python tools/session_review.py

# cashier ledger + reconciliation on its own
python tools/cashier.py

# log a live session (asks one question at a time), then open the live review
python tools/live_log.py add
python tools/live_log.py report --bankroll 1500
```

On Windows, `Review last session.bat` and `Open notebooks.bat` do the same with a double-click.
`Tournament review.bat` imports tournament files and opens the tournament review: the answer first, then the
biggest leak with example hands, where the money went, and what to work on (`tools/tourney_review.py`).
`Log live session.bat` logs a live session and opens the live review (`tools/live_log.py`; run
`python tools/live_log.py --help` for list, fix and void).
`Ladder simulations.bat` runs 1,000 simulated futures climbing the stakes ladder ($5.50 → $55 tournaments, built from
your real $5–60 results; 2¢/5¢ → 25¢/50¢ cash, built from your own spread) and opens a report with bankroll and
stake-mix charts at 1k/5k/10k entries and 1k–100k hands, each continuing from your real history. The report's charts are
interactive (hover tooltips per run, wheel zoom, drag to pan; `tools/ladder_report.js`, no libraries, works offline).
`tools/ladder_sims.py` exports the inputs, `tools/ladder_sims.R` simulates and also saves static ggplot2 images; needs R
with ggplot2, dplyr, tidyr, scales and jsonlite.

## Project layout

```
pokerlab/          parser, replay engine, storage, report (standard library only)
tools/             session_review.py, cashier.py, tourney_review.py, live_log.py, ladder_sims.py + .R, strip_notebook_output.py (git filter)
notebooks/         01 first look · 02 then vs now · 03 starting-hand deep-dive · 04 full picture · 05 variance · 06 10–15bb drill · 07 roadmap
PARSER.md          full parser documentation: formats, tables, design notes, known limits
data/              (not in git) vault, databases, exports, reports, ledger
```

## Scope and limits

- Winning Poker Network cash games and tournaments ("All-in or Fold" format excluded). Other sites are not supported yet.
- After-play analysis only: it is not a HUD, a real-time aid or a bot, and it never reads or controls a poker client.
- All personal data lives in `data/`, which is excluded from version control.

See **[PARSER.md](PARSER.md)** for the full technical documentation.
