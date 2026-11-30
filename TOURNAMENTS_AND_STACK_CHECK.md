# Stack check, cashier pickup, and tournaments

## Stack check (automatic, replaces the per-session cashier step)

Code: `pokerlab/stackchain.py`. Table: `stack_chain` / `exports/stack_chain.csv`. Shown on every session review.

At one table, your starting stack in a hand should equal your starting stack in the previous hand plus what you
won or lost in it. Only consecutive hands in the same table stint are compared (no gap over 10 minutes, see
`MULTI_TABLING.md`), because a new stint can start with a fresh buy-in.

| status | meaning |
|---|---|
| `match` | carried over to the cent |
| `explained` | exactly one blind short: a blind posted on a hand you weren't dealt (ACR doesn't write that hand) |
| `top_up` | more than expected: a top-up / auto top-up (rarely, a missing hand you won) |
| `CHECK` | less than expected and not one blind: most likely a missing hand, or leaving and re-buying within 10 minutes |

On all 13,587 cash hands: 12,666 match, 731 top-ups, 1 explained, 2 to check (both under $2,
and both also flagged by the cashier reconciliation).

The cashier check still exists for exact buy-in/cash-out and account balance. ACR stores no transaction history on
disk, so the data comes from the cashier: use **Financial History → export to Excel**. The resulting
`Financial History_<date>.xlsx` in **Downloads** is picked up automatically (read only, never moved). It holds your
whole history in one file, and re-exporting later is fine because transactions are keyed by ID. Saved `.html` pages
or exports placed in `data\cashier\` still work too.

The first export (2026-11-30) added 4,505 transactions back to Feb 2023, with 0 conflicts against the 100 already in
the ledger. Reconciliation now normalises stakes (`5/10` → `5.00/10.00`) and accepts any game code (`OM`, `5OHL`).
Before that fix, $0.25/$0.50+ and Omaha table sessions never matched their hands. Result: 128 match, 27 explained,
93 to check. Most of the 93 are 2023–2024 table sessions whose hand histories were never exported from HM3
(70 with no hands at all). Those hand histories no longer exist (another computer, sometimes no tracker running),
so for 2023–2024 the cashier, not the hand database, is the complete record of cash results.

Table sessions with no hand histories at all now get their own status, `no_hands` ("no hand history"), so
"to check" only lists things you can act on: 128 match, 27 explained, 70 no hand history, 23 to check. The
session review and `python tools\cashier.py` also show **cash results by year**: the cashier (complete) next to
the hand database, the difference, and how many table sessions had no hands. Use the hand histories for
playing-style stats and the cashier for totals.

## Tournaments

Code: `pokerlab/tourney.py`. Data: `data\tourney\` (its own vault, `tourney.sqlite`, `exports\`), kept apart from cash.
Runs automatically from `Review last session.bat`, or by hand: `python -m pokerlab tourney "C:\HM3Archive"`.

**Hands.** A tournament hand is rewritten into the cash shape and parsed by the same parser and money check. The
header is rebuilt, `$` goes in front of chip amounts, and `| Rake $0.00` is added to pot lines. So money columns are
**chips** and `*_bb` columns are big blinds at that level. `tourney_hands` adds tournament ID, level and ante.

**Results.** From ACR's `.ots` summaries. Only your own row is stored. ACR writes a summary each time you bust; the
latest one lists all your entries with final places, so each tournament is read once from its latest summary, with
one row per entry, each costing one buy-in + fee. Buy-ins come from the summary file name: the hand-history file
names say `BUYIN-0` for every tournament, which is wrong.

**Current data:** 19,791 hands, 241 tournaments, 317 entries, 2023 to 2025.

Known limits
- **Promotions come only from the cashier ledger.** `python -m pokerlab tourney` prints the cashier cross-check:
  tournament money in/out across all tournament types, plus Promotions/Bonuses. For example, a Daily Double Rewards
  payment. The cashier net and the summaries net differ. The cashier also covers
  tournaments with no summary file, and summaries count ticket prizes and ticket entries differently. **The cashier
  is the money source of truth**; the summaries give finishes per tournament.
- 35 hands (0.18%) fail the money check because of an ACR quirk in multi-way all-ins with side pots: the "uncalled
  bet returned" amount is larger than the player put in. They're flagged and left out of analysis.
- 13 hands of "All-in or Fold" format and 106 hands you weren't dealt into (busted / sitting out) are skipped.
- Bounties (PKO) aren't broken out separately: the summary prize is what's counted.
