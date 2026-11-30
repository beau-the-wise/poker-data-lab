# Multi-tabling detection

How many tables were you playing at once? Code: `pokerlab/tabling.py`. Built automatically by
`python -m pokerlab build` and by `Review last session.bat`.

## What the hand histories give us (and don't)

| available | not available |
|---|---|
| hand **start** time (UTC, whole seconds) | when a hand ended |
| table name (`Temecula 9-max Seat #3 is the button`) | when you sat down or left |
| Blitz entry number, only in the per-entry file name (`RUSHID-G…T<entry>`) | hands you sat out (you weren't dealt, so ACR doesn't write them) |

## Method

1. **Table identity.** Regular tables are identified by name. Every Blitz hand is labelled "Blitz Poker",
   so Blitz entries are told apart by the entry number in their `RUSHID` file name. That number is kept
   even when the same hand also appears in an HM3 export, because duplicates are dropped by hand ID.
2. **Table stints.** A stint is a run of your hands at one table with no gap over **10 minutes**. Its
   interval runs from the first hand's start to the last hand's start. No end time is assumed for the
   last hand, so stints are a **lower bound** on the time you were seated.
3. **Tables open at a hand** (`hands.tables_open`) is the number of stints whose interval contains that
   hand's start time, including its own stint. Two tables only count as simultaneous when you were dealt
   in at one between two hands you were dealt at the other. Closing table A and then opening table B
   counts as 1, never 2.
4. **Sessions** are the existing ones: a 30-minute gap with no hands starts a new session. A stint can
   never span two sessions.

## Fields

`hands` table / `hands.csv`: `table_name`, `table_key`, `tables_open`.
`table_stints` table / `table_stints.csv`: one row per stint.
`data/reports/sessions/sessions.csv`, one row per session, adds:

| column | meaning |
|---|---|
| `max_tables` | most tables open at any one hand |
| `avg_tables` | time-weighted average over observed stint time; blank when not reliable |
| `tabling_class` | the table count most of the session's hands were played at: `single-table` / `2-table` / `3-table` / `4+ tables` |
| `pct_hands_1 … pct_hands_4+` | share of hands played at each table count |
| `min_at_1 … min_at_4+` | minutes of observed stint time at each table count |
| `observed_min` | total stint time (can be shorter than the session) |
| `tabling_flags` | reasons to be careful, see below |

Flags: `few_hands` (under 30 hands), `mixed_table_counts` (under 75% of hands at the main count),
`brief_overlap_only` (the max came from a short overlap, such as opening a new table before closing the
old one), `many_one_hand_stints`, `avg_not_reliable` (stints cover under half the session, or too few
hands), `blitz_entry_unknown` (Blitz hands with no per-entry file, all treated as one entry).

## Comparing results by table count (later)

Use the hand-level field, not the session label, so mixed sessions are split correctly:

```python
h = hands.merge(results, on="hand_id")
h["tables"] = h.tables_open.clip(upper=4)          # 4 = 4+
by = h.groupby("tables").agg(hands=("hand_id", "size"), net_bb=("hero_net_bb", "sum"), net_usd=("hero_net", "sum"))
by["bb_per_100"] = 100 * by.net_bb / by.hands
```

For hands or profit per hour, divide by the matching `min_at_*` totals from `sessions.csv`.
**All-in adjusted EV is not computed anywhere in the lab yet**, so EV BB/100 by table count has to wait
until an all-in equity calculation is added.

## Known limits

- **Undercounts, never overcounts.** Checked against the cashier ledger's sit-down/leave times
  (554 hands, Nov 2025 to Nov 2026): no hand was overcounted. 13 hands read one table lower: the few
  minutes before your first hand / after your last hand at a table, and an 8-minute sit at a table where
  you were never dealt a hand.
- Sitting out at one table while playing another counts as one table. You weren't playing it.
- A gap of 10+ minutes at the same table splits the stint, so a long sit-out there counts as leaving.
- Timestamps are whole seconds, so two hands starting in the same second still count correctly
  (both stints include that second).
- Hands with no readable timestamp, truncated hands, and hands you weren't dealt into are dropped by the
  parser (logged in `parse_issues`), so they can't affect the counts. Duplicate hands are dropped by hand ID.
- The method only depends on the header and table lines, which are the same in the 2023, 2024, 2025 and
  2026 files. If a future ACR export changes those lines, the parser logs the change instead of guessing.
