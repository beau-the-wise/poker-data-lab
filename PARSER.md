# Poker Data Lab

A private, local-first lab for studying **your own completed** No-Limit Hold'em hands.
It turns hand-history text files into a clean SQLite database and CSV files, then writes a
descriptive report. Everything runs offline with the Python standard library: no installs,
no network calls, no cloud.

**What it is not.** It's not a HUD, a real-time helper, a bot, or a scraper, and it doesn't
read or control any poker client. It only reads text files after you've finished playing.

---

## Quick start (Windows, macOS, Linux)

Requires Python 3.9 or newer. Run these from inside the `poker-data-lab` folder:

```bash
# 1. import your hand-history files (a folder or individual .txt files), build, and report
python -m pokerlab all "C:\path\to\your\HM3 export folder"

# later: add new files (already-imported files are recognised and skipped)
python -m pokerlab ingest "C:\path\to\new files"

# rebuild the database from the stored copies (e.g. after a parser change)
python -m pokerlab build

# regenerate the report and CSV exports
python -m pokerlab report
```

Output goes to `data/` next to the code. You can change that with `--data-dir D:\somewhere`.

## Day-to-day (session review + cashier ledger)

1. Play, then **close ACR** (it flags any running `python.exe`).
2. Double-click **`Review last session.bat`**. It imports new cash-game files from `C:\ACR Poker\handHistory`
   and `C:\HM3Archive`, imports any new cashier pages, and opens a review of your latest session.
3. Now and then, in ACR's cashier, save the transaction-history page into **`data\cashier\`**. Overlaps are
   fine (keyed by transaction ID). Every table session is then checked against your hand histories.

Audit trail lives in `data\ledger\`: `ledger.sqlite` (append-only cashier ledger + import log + conflicts),
`sources\` (read-only copies of every imported page), `cashier_transactions.csv`, `reconciliation.csv`.
Sessions with time, results and rake: `data\reports\sessions\sessions.csv`. See `tools\cashier.py` and
`tools\session_review.py` for details.

## Supported input

**Format:** Hold'em Manager 3 exports of Winning Poker Network (ACR) cash-game hands, as in
`MyHM3Database.<date>.WPN.Hand1-1000.txt`. Every line shape in the parser was taken from
real sample files, nothing was guessed. Those files contained:

- NLHE (main focus), plus PLO, 5-card PLO Hi/Lo, NL Omaha and one fixed-limit hand. All of these
  are parsed, but the report analyses **NLHE only**.
- Antes, bomb pots, run-it-twice, side pots, all-in cash-outs, dead/missed-blind posts, players
  sitting out or waiting for the big blind, and screen names that contain spaces.

Other sites, other exporters and ClubWPT Gold are **not supported**. Any line the parser
doesn't recognise is logged in `parse_issues` rather than guessed at. Only add ClubWPT Gold if
you have an official export *and* its rules allow this kind of after-play analysis.

## Where your data lives

```
data/
  raw/            byte-for-byte, read-only copies of imported files (+ manifest.json with SHA-256)
  lab.sqlite      the database (disposable: always rebuilt from raw/)
  exports/        full tables as CSV, for pandas / R / scikit-learn
  reports/        summary.md plus each summary table as CSV
```

Your original files are only ever **read**. The tool copies each one into `data/raw/`, names
the copy by its SHA-256 fingerprint, checks the copy matches, and marks it read-only.

`data/raw/` still contains everyone's screen names, because the originals do. Keep the
`data/` folder private, and don't put it in a synced or shared folder such as OneDrive
or a public GitHub repo. The included `.gitignore` already excludes it.

---

## How it works (design choices in plain language)

**1. Split and match known line shapes** (`pokerlab/parser_wpn.py`)
A file is cut into hands at each `Hand #` line. Each line is matched against a list of known
patterns ("X raises $A to $B", "Uncalled bet ($X) returned to Y", ...). Screen names can contain
spaces, so the parser matches names against that hand's seat list instead of splitting on spaces.

**2. Money in integer cents**
$0.07 is stored as 7. Floating-point numbers can't represent most cents exactly, and this
project relies on an exact money check (point 4).

**3. Replay each hand to rebuild the decision context** (`pokerlab/features.py`)
A hand history only says what happened. The things you need to study a decision aren't
printed: pot size, amount to call, stacks, how many raises came before. The tool replays every
action in order, the way a dealer tracks the pot, and saves those values **as they were just
before each action**.

Two WPN quirks this handles:
- In `raises $A to $B`, only `$B` (the total for the street) is reliable. An open shows up as
  `raises $1.43 to $1.43`. So the money added is `B − what the player already had in`.
- `posts dead $0.07` at 2¢/5¢ is a combined post: 2¢ dead and 5¢ live. `posts dead $0.02` is
  dead money only.

**4. A money check on every hand**
For each hand: *money everyone put in − uncalled bets returned* must equal *what was paid out
+ rake + jackpot fee*, to the cent. A hand that fails is still stored, but it's flagged and left
out of the analysis. On the sample data, all **12,958 / 12,958** loaded hands pass.

**5. Report problems, never drop them silently**
Each problem goes into the `parse_issues` table with a severity:
- `error`: the hand was skipped (for example, you weren't dealt in).
- `warning`: the hand was loaded but is excluded from the analysis.
- `info`: nothing to do.

The original line is saved with names replaced by `<HERO>` / `<seat3>`.

**6. Opponents stay anonymous, and can't be profiled**
The database never stores screen names. You're `HERO`. Every opponent is `OPP` plus a seat
and position *within one hand*. There's deliberately **no stable opponent ID**, so the data
can't be used to build a profile of any particular player. It's about your decisions.

**7. Separate decisions from outcomes (to avoid leakage)**
Outcomes (net won, showdown) are in their own table, `hand_results`. The ML-ready file
`exports/hero_decisions.csv` holds only information available *at the moment of each decision*.
For example, "was hero the preflop aggressor" is left blank on preflop rows, because during a
preflop decision it would partly reveal that same decision.

**8. Rebuildable database**
`lab.sqlite` is always rebuilt from `data/raw/`. If the parser improves, run `build` and every
hand is re-parsed the same way.

## The tables

| table | one row per | key columns |
|---|---|---|
| `hands` | hand | time, game, stakes, table size, hero position & cards, board, hero VPIP/PFR/3-bet flags, `analysis_ok` |
| `hand_players` | dealt-in seat | `HERO`/`OPP`, position, starting stack (bb), cards shown at showdown |
| `actions` | betting action (anyone's) | street, position, action, amount, pot before, to call, stack/effective stack (bb), raises before, `facing` |
| `hand_results` | hand | hero invested / collected / net ($ and bb), showdown, rake, money-check result |
| `parse_issues` | problem found | severity, code, redacted line |
| `table_stints` | run of hero's hands at one table | table key, start/end, hands. `hands` also has `table_name`, `table_key`, `tables_open`. See `MULTI_TABLING.md` |
| `source_files` | imported file | original name, SHA-256 |

Notes:
- Pot sizes are **before rake**. The site's own "Main pot" lines show the pot after rake.
- `facing` preflop is `unopened` / `limped` / `facing_open` / `facing_3bet` / `facing_4bet_plus`.
  Postflop it's `no_bet` / `facing_bet` / `facing_raise` / `facing_3bet_plus`.
- `size_pct_pot`: for a bet it's bet ÷ pot. For a raise it's the extra amount beyond a call ÷ the
  pot after calling.
- Positions: the players who actually posted the blinds are SB/BB. The others are labelled from
  the button backwards (BTN, CO, HJ, LJ) and from the front (UTG, UTG+1...). In a 6-max game
  with 6 players that's UTG, HJ, CO, BTN, SB, BB.

## Using the data

**pandas**
```python
import pandas as pd, sqlite3
con = sqlite3.connect("data/lab.sqlite")
dec = pd.read_sql("SELECT * FROM actions a JOIN hands h USING(hand_id) WHERE a.is_hero=1", con)
# or simply: dec = pd.read_csv("data/exports/hero_decisions.csv")
dec.groupby(["street", "facing"])["action"].value_counts(normalize=True)
```

**R**
```r
library(DBI); con <- dbConnect(RSQLite::SQLite(), "data/lab.sqlite")
hands <- dbGetQuery(con, "SELECT * FROM hands WHERE game='NLHE' AND analysis_ok=1 AND is_bomb_pot=0")
# or: read.csv("data/exports/hero_decisions.csv")
```

## How to check the results yourself

1. **Spot-check a hand.** Pick a `hand_id`, open the original file at `hands.start_line`, and
   compare it with `SELECT * FROM actions WHERE hand_id='...' ORDER BY seq`. Check that
   pot_before and to_call match what you'd work out by hand.
2. **Money check.** `SELECT SUM(accounting_ok), COUNT(*) FROM hand_results;` should be equal.
3. **Compare with HM3.** Filter HM3 to the same hands (NLHE, same dates). Hand counts, VPIP,
   PFR and total bb won should be close. HM3 may define some stats slightly differently, and
   this tool excludes bomb pots from the analysis.
4. **Read `parse_issues`.** In the sample data it only contains 2 hands where you weren't dealt in.

## Known limits

- **All-in cash-outs:** the cash-out amount is added to your net, but it's 5 hands with an
  unclear payout rule. Check them in HM3 if exact totals matter.
- **Dead button:** if the button seat is empty, the last player before the blinds is still
  labelled BTN.
- **Positions in Omaha/limit games:** computed, but those games are outside the report's scope.
- **Run-it-twice:** the `flop/turn/river` columns hold board 1. Board 2 is in `board2`.
