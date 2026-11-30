"""Turn a parsed Hand into analysis rows by replaying its actions in order.

Why replay? A hand history only prints what happened. Things you need to
study a decision - pot size, amount to call, stack sizes, how many raises came
before - are not printed, so we rebuild them step by step, the way a dealer
tracks the pot.

Every value attached to an action describes the moment BEFORE that action
(pot_before, to_call, stack_before ...). Nothing about later streets or the
final result is attached to an action. That is what keeps the decision table
free of outcome leakage.

Rows produced per hand:
  hand          one dict  -> table `hands`
  players       one dict per dealt-in seat -> table `hand_players`
  actions       one dict per betting action -> table `actions`
  result        one dict  -> table `hand_results` (outcomes: keep away from ML features)
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .parser_wpn import Hand, Issue

RANKS = "23456789TJQKA"
STREETS = ["preflop", "flop", "turn", "river"]
VOLUNTARY = {"fold", "check", "call", "bet", "raise"}


def hand_class(cards: List[str]) -> Optional[str]:
    """['Kh','Jh'] -> 'KJs'; ['Ad','Jh'] -> 'AJo'; ['Tc','Td'] -> 'TT'. Hold'em only."""
    if len(cards) != 2:
        return None
    (r1, s1), (r2, s2) = (cards[0][0], cards[0][1]), (cards[1][0], cards[1][1])
    if r1 not in RANKS or r2 not in RANKS:
        return None
    hi, lo = sorted([r1, r2], key=RANKS.index, reverse=True)
    if hi == lo:
        return hi + lo
    return hi + lo + ("s" if s1 == s2 else "o")


def assign_positions(hand: Hand, dealt: List[int]) -> Dict[int, str]:
    """Position labels for dealt-in seats.

    Seats are ordered clockwise starting left of the button. The players who
    actually posted the small/big blind are SB/BB (handles missed blinds). In a
    bomb pot nobody posts blinds, so the first two seats left of the button are
    labelled SB/BB. The rest are labelled from the button backwards
    (BTN, CO, HJ, LJ) and from the front (UTG, UTG+1, UTG+2).
    """
    if not dealt:
        return {}
    width = max(max(hand.seats), hand.max_seats, hand.button_seat) + 1
    order = sorted(dealt, key=lambda s: (s - hand.button_seat - 1) % width)
    by_name = {seat.name: seat.seat for seat in hand.seats.values()}
    sb_seat = next((by_name[a.name] for a in hand.actions if a.kind == "post_sb"), None)
    bb_seat = next((by_name[a.name] for a in hand.actions if a.kind == "post_bb"), None)

    labels: Dict[int, str] = {}
    if len(order) == 2:  # heads-up: the button is also the small blind
        btn = hand.button_seat if hand.button_seat in order else order[-1]
        for s in order:
            labels[s] = "BTN" if s == btn else "BB"
        return labels
    if sb_seat is None and bb_seat is None and hand.is_bomb_pot:
        sb_seat, bb_seat = order[0], order[1]
    if sb_seat in order:
        labels[sb_seat] = "SB"
    if bb_seat in order:
        labels[bb_seat] = "BB"
    rest = [s for s in order if s not in labels]
    n = len(rest)
    tail = ["LJ", "HJ", "CO", "BTN"]
    head = ["UTG", "UTG+1", "UTG+2", "UTG+3", "UTG+4"]
    if n == 1:
        names = ["BTN"]
    elif n <= 4:
        names = ["UTG"] + tail[-(n - 1):]
    else:
        names = head[: n - 4] + tail
    for s, label in zip(rest, names):
        labels[s] = label
    return labels


def build_rows(hand: Hand, file_id: int) -> Tuple[dict, List[dict], List[dict], dict, List[Issue]]:
    issues: List[Issue] = []
    bb = hand.bb or 1
    by_name = {s.name: s for s in hand.seats.values()}
    hero = hand.hero_name

    dealt = sorted(hand.summary_seats) or sorted(s.seat for s in hand.seats.values() if not s.sitting_out)
    positions = assign_positions(hand, dealt)
    pos_of = positions  # seat number -> position label

    def bbs(cents: Optional[float]) -> Optional[float]:
        return None if cents is None else round(cents / bb, 4)

    def dollars(cents: Optional[int]) -> Optional[float]:
        return None if cents is None else round(cents / 100, 2)

    # ---- replay state
    invested: Dict[str, int] = {n: 0 for n in by_name}                # total money put in this hand
    street_commit: Dict[str, int] = {n: 0 for n in by_name}           # live money on the current street
    folded = set()
    dealt_names = {hand.seats[s].name for s in dealt if s in hand.seats}
    pot = 0
    current = "preflop"
    raises_on_street = 0
    limpers = 0
    last_pf_raiser: Optional[str] = None

    hero_vpip = hero_pfr = hero_3bet_opp = hero_3bet = 0
    hero_saw_street = {"preflop": 1, "flop": 0, "turn": 0, "river": 0}
    action_rows: List[dict] = []

    for a in hand.actions:
        if a.street != current:
            # New betting round: live bets reset, raise counter resets.
            current = a.street
            street_commit = {n: 0 for n in by_name}
            raises_on_street = 0
        seat = by_name[a.name]
        stack_before = seat.stack - invested[a.name]
        max_commit = max(street_commit.values()) if street_commit else 0
        to_call = max(0, min(max_commit - street_commit[a.name], stack_before))
        active_before = len([n for n in dealt_names if n not in folded])
        others = [seat_.stack - invested[n] for n, seat_ in by_name.items()
                  if n in dealt_names and n not in folded and n != a.name]
        eff_stack = min(stack_before, max(others)) if others else stack_before

        if current == "preflop":
            if raises_on_street == 0:
                facing = "limped" if limpers else "unopened"
            else:
                facing = {1: "facing_open", 2: "facing_3bet"}.get(raises_on_street, "facing_4bet_plus")
        else:
            facing = {0: "no_bet", 1: "facing_bet", 2: "facing_raise"}.get(raises_on_street, "facing_3bet_plus")

        # Money this action adds to the pot.
        if a.kind == "raise":
            added = (a.to_amount or 0) - street_commit[a.name]
            if added <= 0:
                issues.append(Issue("warning", "raise_amount", "Raise 'to' amount not above player's commitment",
                                    a.line_no, None, hand.hand_id))
                added = 0
        elif a.kind in ("fold", "check"):
            added = 0
        else:
            added = a.amount

        size_pct_pot = None
        if a.kind == "bet" and pot > 0:
            size_pct_pot = round(added / pot, 4)
        elif a.kind == "raise":
            # raise size beyond a call, as a fraction of the pot after calling
            base = pot + to_call
            if base > 0:
                size_pct_pot = round(((a.to_amount or 0) - max_commit) / base, 4)

        is_hero = a.name == hero
        row = {
            "hand_id": hand.hand_id,
            "seq": a.seq,
            "street": current,
            "seat": seat.seat,
            "position": pos_of.get(seat.seat),
            "is_hero": int(is_hero),
            "action": a.kind,
            "is_voluntary": int(a.kind in VOLUNTARY),
            "amount": dollars(added),
            "amount_bb": bbs(added),
            "to_amount": dollars(a.to_amount),
            "to_amount_bb": bbs(a.to_amount),
            "is_all_in": int(a.all_in),
            "pot_before": dollars(pot),
            "pot_before_bb": bbs(pot),
            "to_call": dollars(to_call),
            "to_call_bb": bbs(to_call),
            "stack_before_bb": bbs(stack_before),
            "eff_stack_bb": bbs(eff_stack),
            "n_active_before": active_before,
            "raises_before": raises_on_street,
            "facing": facing,
            "size_pct_pot": size_pct_pot,
        }
        action_rows.append(row)

        # Hero preflop statistics (opportunity based).
        if is_hero and current == "preflop" and a.kind in VOLUNTARY:
            if a.kind in ("call", "raise"):
                hero_vpip = 1
            if a.kind == "raise":
                hero_pfr = 1
            if raises_on_street == 1:
                hero_3bet_opp = 1
                if a.kind == "raise":
                    hero_3bet = 1

        # Update state.
        invested[a.name] += added
        pot += added
        if a.kind in ("post_sb", "post_bb", "post", "call", "bet", "raise"):
            street_commit[a.name] += added
        elif a.kind == "post_dead":
            # WPN "posts dead" comes in two forms (both seen in the sample data):
            #   SB+BB combined (e.g. $0.07 at 2c/5c): the BB part is live and counts
            #     toward this player's bet; the SB part is dead money.
            #   SB only (e.g. $0.02 at 2c/5c): all dead; the player's bet starts at 0.
            # The money check in this module flags any hand where this assumption fails.
            if added >= hand.sb + hand.bb:
                street_commit[a.name] += hand.bb
        if a.kind == "fold":
            folded.add(a.name)
        if a.kind in ("bet", "raise"):
            raises_on_street += 1
            if current == "preflop":
                last_pf_raiser = a.name
        if current == "preflop" and a.kind == "call" and raises_on_street == 0:
            limpers += 1

    # Which streets hero saw (hero not folded when that street's cards came).
    hero_folded_on = None
    for r in action_rows:
        if r["is_hero"] and r["action"] == "fold":
            hero_folded_on = r["street"]
            break
    board1 = hand.boards.get(1, [])
    reached = {"flop": len(board1) >= 3, "turn": len(board1) >= 4, "river": len(board1) >= 5}
    for st in ("flop", "turn", "river"):
        if reached[st] and (hero_folded_on is None or STREETS.index(hero_folded_on) >= STREETS.index(st)):
            hero_saw_street[st] = 1
    final_street = "river" if reached["river"] else "turn" if reached["turn"] else "flop" if reached["flop"] else "preflop"

    # ---- money: invested (net of uncalled bets) vs paid out
    for name, amt in hand.uncalled.items():
        if name in invested:
            invested[name] -= amt
    total_in = sum(invested.values())
    total_won = sum(hand.summary_won.values())
    diff = total_in - (total_won + hand.rake + hand.jp_fee)
    accounting_ok = int(diff == 0)
    if not accounting_ok:
        issues.append(Issue("warning", "accounting_mismatch",
                            f"Money in ({total_in}c) != paid out + rake + jackpot fee "
                            f"({total_won}+{hand.rake}+{hand.jp_fee}c), diff {diff}c",
                            hand.start_line, None, hand.hand_id))

    hero_seat = by_name[hero].seat if hero in by_name else None
    hero_invested = invested.get(hero, 0)
    hero_collected = hand.summary_won.get(hero, 0)
    hero_cashout = hand.cashouts.get(hero, 0)
    hero_net = hero_collected + hero_cashout - hero_invested
    went_sd = int(hero in hand.showed_in_summary)

    is_holdem = hand.game.endswith("HE")
    hand_row = {
        "hand_id": hand.hand_id,
        "file_id": file_id,
        "start_line": hand.start_line,
        "played_at_utc": hand.played_at,
        "table_name": hand.table_name,
        "game": hand.game,
        "game_raw": hand.game_raw,
        "stakes": f"{hand.sb / 100:.2f}/{hand.bb / 100:.2f}",
        "sb": dollars(hand.sb),
        "bb": dollars(hand.bb),
        "ante": dollars(hand.ante),
        "max_seats": hand.max_seats,
        "n_dealt": len(dealt),
        "is_bomb_pot": int(hand.is_bomb_pot),
        "is_run_it_twice": int(hand.is_run_it_twice),
        "hero_seat": hero_seat,
        "hero_position": pos_of.get(hero_seat) if hero_seat else None,
        "hero_start_stack_bb": bbs(by_name[hero].stack) if hero in by_name else None,
        "hero_cards": " ".join(hand.hero_cards),
        "hero_hand_class": hand_class(hand.hero_cards) if is_holdem else None,
        "flop": " ".join(board1[:3]) or None,
        "turn": board1[3] if len(board1) > 3 else None,
        "river": board1[4] if len(board1) > 4 else None,
        "board2": " ".join(hand.boards.get(2, [])) or None,
        "final_street": final_street,
        "hero_vpip": None if hand.is_bomb_pot else hero_vpip,
        "hero_pfr": None if hand.is_bomb_pot else hero_pfr,
        "hero_3bet_opp": None if hand.is_bomb_pot else hero_3bet_opp,
        "hero_3bet": None if hand.is_bomb_pot else hero_3bet,
        "hero_saw_flop": hero_saw_street["flop"],
        "hero_saw_turn": hero_saw_street["turn"],
        "hero_saw_river": hero_saw_street["river"],
        "hero_was_pf_aggressor": int(last_pf_raiser == hero) if last_pf_raiser else 0,
        "n_warnings": 0,          # filled in by the loader
        "analysis_ok": 0,         # filled in by the loader
    }

    player_rows = []
    for s in dealt:
        st = hand.seats.get(s)
        if st is None:
            continue
        player_rows.append({
            "hand_id": hand.hand_id,
            "seat": s,
            "player": "HERO" if st.name == hero else "OPP",
            "position": positions.get(s),
            "start_stack": dollars(st.stack),
            "start_stack_bb": bbs(st.stack),
            "shown_cards": " ".join(hand.shown.get(st.name, [])) or None,
        })

    result_row = {
        "hand_id": hand.hand_id,
        "hero_invested": dollars(hero_invested),
        "hero_collected": dollars(hero_collected),
        "hero_cashout": dollars(hero_cashout),
        "hero_net": dollars(hero_net),
        "hero_net_bb": bbs(hero_net),
        "hero_went_to_showdown": went_sd,
        "hero_won_at_showdown": int(went_sd and hero_collected > 0),
        "total_pot": dollars(hand.total_pot),
        "rake": dollars(hand.rake),
        "jp_fee": dollars(hand.jp_fee),
        "accounting_ok": accounting_ok,
        "accounting_diff": dollars(diff),
    }
    return hand_row, player_rows, action_rows, result_row, issues
