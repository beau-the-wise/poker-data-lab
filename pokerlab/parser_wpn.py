"""Parser for WPN / ACR hand histories as exported by Hold'em Manager 3.

Design in plain language
------------------------
* A file is split into hands at every line that starts with "Hand #".
* Each line in a hand is matched against a fixed list of KNOWN line shapes.
  Anything that matches none of them is recorded as an issue (with player
  names redacted) instead of being silently skipped.
* Player names can contain spaces ("on the rim"), so action lines are matched
  against the names listed in that hand's seat lines, never split on spaces.
* Money is held in integer cents. That makes the per-hand accounting check
  (money put in == money paid out + rake) exact, with no float rounding.
* The parser only builds plain Python objects. Positions, pot sizes and other
  derived features are computed afterwards in features.py.

Only formats seen in real sample files are supported. If WPN/HM3 adds a new
line shape, it shows up in the parse-issues report rather than being guessed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple

M = r"\$([\d,]+(?:\.\d+)?)"  # a money amount like $1,234.56


def to_cents(text: str) -> int:
    text = text.replace(",", "")
    if "." in text:
        whole, frac = text.split(".", 1)
        frac = (frac + "00")[:2]
    else:
        whole, frac = text, "00"
    return int(whole or 0) * 100 + int(frac)


def parse_cards(text: str) -> List[str]:
    """'[7h 8s 5h] [5d]' -> ['7h', '8s', '5h', '5d']"""
    cards: List[str] = []
    for group in re.findall(r"\[([^\]]*)\]", text):
        cards.extend(group.split())
    return cards


# ---------------------------------------------------------------- data model

@dataclass
class Issue:
    severity: str          # 'error' (hand skipped) | 'warning' (hand kept, flagged) | 'info'
    code: str              # short machine-readable reason
    message: str
    line_no: Optional[int] = None
    line_redacted: Optional[str] = None
    hand_id: Optional[str] = None


@dataclass
class Seat:
    seat: int
    name: str
    stack: int             # cents at start of hand
    sitting_out: bool = False


@dataclass
class Action:
    seq: int
    street: str            # preflop | flop | turn | river
    name: str
    kind: str              # post_sb, post_bb, post_ante, post_dead, post, fold, check, call, bet, raise
    amount: int = 0        # number printed after the verb (cents)
    to_amount: Optional[int] = None  # raises only: the "to $X" total for the street
    all_in: bool = False
    line_no: int = 0


@dataclass
class Hand:
    hand_id: str
    source: str
    start_line: int
    game_raw: str
    limit: str
    game: str              # short code, e.g. NLHE, PLO
    sb: int
    bb: int
    ante: int
    played_at: str         # ISO 8601, UTC
    table_name: str = ""
    max_seats: int = 0
    button_seat: int = 0
    seats: Dict[int, Seat] = field(default_factory=dict)
    actions: List[Action] = field(default_factory=list)
    hero_name: Optional[str] = None
    hero_cards: List[str] = field(default_factory=list)
    boards: Dict[int, List[str]] = field(default_factory=dict)   # run number -> board
    is_bomb_pot: bool = False
    is_run_it_twice: bool = False
    had_showdown: bool = False
    uncalled: Dict[str, int] = field(default_factory=dict)
    collected: Dict[str, int] = field(default_factory=dict)      # from "collected ... from pot" lines
    summary_won: Dict[str, int] = field(default_factory=dict)    # from SUMMARY "won $X" lines
    cashouts: Dict[str, int] = field(default_factory=dict)
    shown: Dict[str, List[str]] = field(default_factory=dict)
    showed_in_summary: set = field(default_factory=set)          # names that showed (won or lost)
    summary_seats: set = field(default_factory=set)              # seats dealt in (listed in SUMMARY)
    total_pot: Optional[int] = None
    rake: int = 0
    jp_fee: int = 0
    issues: List[Issue] = field(default_factory=list)


# -------------------------------------------------------------- line shapes

HEADER = re.compile(
    r"^Hand #(?P<id>\d+) - (?P<game>.+?) ?\((?P<limit>No Limit|Pot Limit|Fixed Limit)\) - "
    r"\$(?P<sb>[\d.,]+)/\$(?P<bb>[\d.,]+)(?:, Ante \$(?P<ante>[\d.,]+))? - "
    r"(?P<dt>\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) UTC$"
)
TABLE = re.compile(r"^(?P<name>.+) (?P<max>\d+)-max Seat #(?P<btn>\d+) is the button$")
SEAT = re.compile(r"^Seat (?P<seat>\d+): (?P<name>.+) \(" + M + r"\)(?P<out> is sitting out)?$")
SEAT_OUT_NO_STACK = re.compile(r"^Seat (\d+): (.+) is sitting out$")
SEAT_PLAY_LATER = re.compile(r"^Seat (\d+): (.+) will be allowed to play after the button$")
STREET = re.compile(
    r"^\*\*\* (?P<s>HOLE CARDS|FLOP|TURN|RIVER|SHOW DOWN|RUN IT TWICE|SUMMARY)(?: (?P<run>\d))? \*\*\*(?P<rest>.*)$"
)
POT_LINE = re.compile(r"^(?:Main pot(?: \d)?|Side pot\(\d+\)) " + M + r" \| Rake " + M + r"$")
UNCALLED = re.compile(r"^Uncalled bet \(" + M + r"\) returned to (?P<name>.+)$")
DEALT = re.compile(r"^Dealt to (?P<name>.+?) \[(?P<cards>[^\]]+)\]$")
TOTAL = re.compile(r"^Total pot " + M + r"(?: \| Rake " + M + r")?(?: \| JP Fee " + M + r")?$")
BOARD = re.compile(r"^Board(?: (?P<run>\d))? \[(?P<cards>[^\]]*)\]$")
SUMMARY_SEAT = re.compile(r"^Seat (?P<seat>\d+): (?P<rest>.+)$")

# Text that follows a player's name on an action line.
PLAYER_LINES: List[Tuple[str, "re.Pattern[str]"]] = [
    # "and is all-in" on a post only happens in tournaments (a stack smaller than the blind/ante)
    ("post_sb", re.compile(r"^posts the small blind " + M + r"(?P<ai> and is all-in)?$")),
    ("post_bb", re.compile(r"^posts the big blind " + M + r"(?P<ai> and is all-in)?$")),
    ("post_ante", re.compile(r"^posts ante " + M + r"(?P<ai> and is all-in)?$")),
    ("post_dead", re.compile(r"^posts dead " + M + r"(?P<ai> and is all-in)?$")),
    ("post", re.compile(r"^posts " + M + r"(?P<ai> and is all-in)?$")),
    ("fold", re.compile(r"^folds$")),
    ("check", re.compile(r"^checks$")),
    ("call", re.compile(r"^calls " + M + r"(?P<ai> and is all-in)?$")),
    ("bet", re.compile(r"^bets " + M + r"(?P<ai> and is all-in)?$")),
    ("raise", re.compile(r"^raises " + M + r" to " + M + r"(?P<ai> and is all-in)?$")),
    ("no_show", re.compile(r"^does not show$")),
    ("show", re.compile(r"^shows \[(?P<cards>[^\]]*)\](?: \(.*\))?$")),
    ("collect", re.compile(r"^collected " + M + r" from (?:main pot(?: \d)?|side pot-\d+)$")),
    ("cashout", re.compile(r"^cashed out hand for " + M + r" \| Cash Out Fee " + M + r"$")),
    ("wait_bb", re.compile(r"^waits for big blind$")),
    ("sit_out", re.compile(r"^sits out$")),
]
BETTING_KINDS = {"post_sb", "post_bb", "post_ante", "post_dead", "post",
                 "fold", "check", "call", "bet", "raise"}

# SUMMARY seat-line outcomes (after the name and optional "(button)" etc.)
SUM_ROLE = re.compile(r"^ \((?:button|small blind|big blind)\)")
SUM_OUTCOMES = [
    ("won", re.compile(r"^ did not show and won " + M + r"$")),
    ("show_won", re.compile(r"^ showed \[(?P<cards>[^\]]*)\] and won " + M + r"(?: with .*)?$")),
    ("show_lost", re.compile(r"^ showed \[(?P<cards>[^\]]*)\] and lost(?: with .*)?$")),
    ("folded", re.compile(r"^ (?:showed \[[^\]]*\] and )?folded on the (?:Pre-Flop|Flop|Turn|River)(?: and did not bet)?$")),
]

GAME_CODES = {"Holdem": "HE", "Omaha": "O", "Omaha H/L": "O8", "5Card Omaha H/L": "5O8"}
LIMIT_CODES = {"No Limit": "NL", "Pot Limit": "PL", "Fixed Limit": "FL"}


# ------------------------------------------------------------------ helpers

def split_hands(lines: List[str]) -> Iterator[Tuple[int, List[Tuple[int, str]]]]:
    """Yield (start_line_no, [(line_no, text), ...]) for each hand. Line numbers are 1-based."""
    block: List[Tuple[int, str]] = []
    start = 0
    for i, raw in enumerate(lines, start=1):
        text = raw.rstrip("\r\n")
        if text.startswith("Hand #"):
            if block:
                yield start, block
            block, start = [], i
        if block or text.startswith("Hand #"):
            block.append((i, text))
        elif text.strip():
            # Non-blank text before the first "Hand #" line.
            yield i, [(i, text)]
    if block:
        yield start, block


def redact(text: str, hand: Optional[Hand]) -> str:
    """Replace every seated name with a neutral token so issue logs never hold screen names."""
    if hand is None:
        return text
    for seat in sorted(hand.seats.values(), key=lambda s: len(s.name), reverse=True):
        token = "<HERO>" if seat.name == hand.hero_name else f"<seat{seat.seat}>"
        text = text.replace(seat.name, token)
    return text


# ------------------------------------------------------------------- parser

def parse_hand(block: List[Tuple[int, str]], source: str) -> Tuple[Optional[Hand], List[Issue]]:
    first_no, first = block[0]
    hm = HEADER.match(first)
    if not hm:
        return None, [Issue("error", "bad_header", "First line is not a recognised hand header; block skipped",
                            first_no, first[:120])]

    limit = hm.group("limit")
    game_raw = hm.group("game").strip()
    hand = Hand(
        hand_id=hm.group("id"),
        source=source,
        start_line=first_no,
        game_raw=f"{game_raw} ({limit})",
        limit=limit,
        game=LIMIT_CODES[limit] + GAME_CODES.get(game_raw, game_raw.replace(" ", "")),
        sb=to_cents(hm.group("sb")),
        bb=to_cents(hm.group("bb")),
        ante=to_cents(hm.group("ante")) if hm.group("ante") else 0,
        played_at=hm.group("dt").replace("/", "-").replace(" ", "T") + "Z",
    )

    def issue(sev: str, code: str, msg: str, line_no: Optional[int] = None, line: Optional[str] = None) -> None:
        hand.issues.append(Issue(sev, code, msg, line_no,
                                 redact(line, hand) if line is not None else None, hand.hand_id))

    section = "seats"      # seats -> play -> summary
    street = "preflop"
    seq = 0
    names_by_len: List[str] = []

    for line_no, text in block[1:]:
        if not text.strip():
            continue

        if section == "seats":
            m = TABLE.match(text)
            if m and not hand.max_seats:
                hand.table_name = m.group("name")
                hand.max_seats = int(m.group("max"))
                hand.button_seat = int(m.group("btn"))
                continue
            m = SEAT.match(text)
            if m:
                s = int(m.group("seat"))
                hand.seats[s] = Seat(s, m.group("name"), to_cents(m.group(3)), bool(m.group("out")))
                continue
            m = SEAT_OUT_NO_STACK.match(text)
            if m:
                s = int(m.group(1))
                hand.seats[s] = Seat(s, m.group(2), 0, True)
                continue
            if SEAT_PLAY_LATER.match(text):
                continue
            # First line that is not table/seat info: the seat list is complete.
            section = "play"
            names_by_len = sorted((s.name for s in hand.seats.values()), key=len, reverse=True)

        m = STREET.match(text)
        if m:
            s, run = m.group("s"), m.group("run")
            if s == "SUMMARY":
                section = "summary"
            elif s == "HOLE CARDS":
                street = "preflop"
            elif s == "RUN IT TWICE":
                hand.is_run_it_twice = True
            elif s == "SHOW DOWN":
                hand.had_showdown = True
            else:  # FLOP / TURN / RIVER, possibly "1"/"2" for run-it-twice boards
                hand.boards[int(run) if run else 1] = parse_cards(m.group("rest"))
                if not hand.is_run_it_twice:
                    street = s.lower()
            continue

        if section == "summary":
            if text == "BombPot":
                hand.is_bomb_pot = True
                continue
            m = TOTAL.match(text)
            if m:
                hand.total_pot = to_cents(m.group(1))
                hand.rake = to_cents(m.group(2)) if m.group(2) else 0
                hand.jp_fee = to_cents(m.group(3)) if m.group(3) else 0
                continue
            m = BOARD.match(text)
            if m:
                hand.boards[int(m.group("run")) if m.group("run") else 1] = m.group("cards").split()
                continue
            m = SUMMARY_SEAT.match(text)
            if m:
                s = int(m.group("seat"))
                seat = hand.seats.get(s)
                rest = m.group("rest")
                if seat is None or not rest.startswith(seat.name):
                    issue("warning", "summary_seat_unknown", "Summary line names a seat/player not in the seat list",
                          line_no, text)
                    continue
                rest = rest[len(seat.name):]
                if rest.endswith(" (cashed out)"):
                    rest = rest[: -len(" (cashed out)")]
                rest = SUM_ROLE.sub("", rest, count=1)
                for kind, pat in SUM_OUTCOMES:
                    om = pat.match(rest)
                    if om:
                        hand.summary_seats.add(s)
                        if kind in ("won", "show_won"):
                            amt = to_cents(om.group(2) if kind == "show_won" else om.group(1))
                            hand.summary_won[seat.name] = hand.summary_won.get(seat.name, 0) + amt
                        if kind in ("show_won", "show_lost"):
                            hand.showed_in_summary.add(seat.name)
                            hand.shown[seat.name] = om.group("cards").split()
                        break
                else:
                    issue("warning", "summary_outcome_unknown", "Unrecognised summary outcome", line_no, text)
                continue
            issue("warning", "unknown_summary_line", "Unrecognised line in SUMMARY", line_no, text)
            continue

        # ---- section == "play"
        if POT_LINE.match(text):
            continue
        m = DEALT.match(text)
        if m:
            hand.hero_name = m.group("name")
            hand.hero_cards = m.group("cards").split()
            continue
        m = UNCALLED.match(text)
        if m:
            hand.uncalled[m.group("name")] = hand.uncalled.get(m.group("name"), 0) + to_cents(m.group(1))
            continue

        matched = False
        for name in names_by_len:
            if not text.startswith(name + " "):
                continue
            rest = text[len(name) + 1:]
            for kind, pat in PLAYER_LINES:
                pm = pat.match(rest)
                if not pm:
                    continue
                matched = True
                if kind in BETTING_KINDS:
                    seq += 1
                    a = Action(seq, street, name, kind, line_no=line_no)
                    if kind == "raise":
                        a.amount = to_cents(pm.group(1))
                        a.to_amount = to_cents(pm.group(2))
                    elif kind not in ("fold", "check"):
                        a.amount = to_cents(pm.group(1))
                    a.all_in = bool(pm.groupdict().get("ai"))
                    hand.actions.append(a)
                elif kind == "show":
                    hand.shown[name] = pm.group("cards").split()
                elif kind == "collect":
                    hand.collected[name] = hand.collected.get(name, 0) + to_cents(pm.group(1))
                elif kind == "cashout":
                    hand.cashouts[name] = hand.cashouts.get(name, 0) + to_cents(pm.group(1))
                break
            if matched:
                break
        if not matched:
            issue("warning", "unknown_line", "Unrecognised line during play", line_no, text)

    # ---- hand-level sanity checks
    if not hand.max_seats:
        issue("error", "no_table_line", "Missing '<table> N-max Seat #X is the button' line")
    if not hand.seats:
        issue("error", "no_seats", "No seat lines found")
    if section != "summary":
        issue("error", "no_summary", "Hand has no *** SUMMARY *** section (truncated?)")
    if hand.hero_name is None:
        issue("error", "hero_not_dealt", "No 'Dealt to' line: hero was not dealt into this hand")
    elif hand.hero_name not in {s.name for s in hand.seats.values()}:
        issue("error", "hero_not_seated", "'Dealt to' player is not in the seat list")
    return hand, hand.issues


def parse_file(path: str, display_name: str) -> Tuple[List[Hand], List[Issue]]:
    """Parse one hand-history file. Returns usable hands and every issue found."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    hands: List[Hand] = []
    issues: List[Issue] = []
    for i, text in enumerate(lines, start=1):
        if "\ufffd" in text:
            issues.append(Issue("warning", "encoding", "Line contained bytes that are not valid UTF-8", i))
    for _start, block in split_hands(lines):
        hand, hand_issues = parse_hand(block, display_name)
        issues.extend(hand_issues)
        if hand is not None and not any(x.severity == "error" for x in hand_issues):
            hands.append(hand)
    return hands, issues
