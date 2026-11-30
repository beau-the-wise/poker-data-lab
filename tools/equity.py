"""Hold'em equity by simulation, vectorised with numpy (no extra installs).

    from equity import hand_classes, combos, equity_vs_range, rank_by_strength

Cards are 0..51: rank = card // 4 (0 = deuce .. 12 = ace), suit = card % 4.
A "hand class" is one of the 169 starting-hand types: 'AA', 'AKs', 'AKo', ...

evaluate7(cards) scores a batch of 7-card hands so that a higher score always means a better hand.
equity_vs_range() deals random villain hands from a range and random boards, and returns hero's share of the pot
(ties split). Checked against well-known matchups in the self-test at the bottom (python tools\\equity.py).
"""
from __future__ import annotations

from functools import lru_cache
from itertools import combinations

import numpy as np

RANKS = "23456789TJQKA"
_STRAIGHTS = [(h, sum(1 << (h - i) for i in range(5))) for h in range(12, 3, -1)] + [(3, (1 << 12) | 0b1111)]


def card(text: str) -> int:
    """'Ah' -> card number."""
    return RANKS.index(text[0].upper()) * 4 + "cdhs".index(text[1].lower())


def _straight_high(mask: np.ndarray) -> np.ndarray:
    out = np.full(mask.shape, -1)
    for high, pat in reversed(_STRAIGHTS):          # lowest first, so higher straights overwrite
        out = np.where((mask & pat) == pat, high, out)
    return out


def evaluate7(cards: np.ndarray) -> np.ndarray:
    """cards: (N, 7) ints -> (N,) scores (category * 13^5 + tiebreaks)."""
    n = cards.shape[0]
    r, s = cards // 4, cards % 4
    ar = np.arange(13)
    counts = (r[:, :, None] == ar).sum(axis=1)                       # (N, 13)
    rmask = ((counts > 0) * (1 << ar)).sum(axis=1)
    scount = (s[:, :, None] == np.arange(4)).sum(axis=1)             # (N, 4)
    fsuit = scount.argmax(axis=1)
    has_flush = scount.max(axis=1) >= 5
    in_f = s == fsuit[:, None]
    fmask = ((((r * in_f)[:, :, None] == ar) & in_f[:, :, None]).any(axis=1) * (1 << ar)).sum(axis=1)

    sf_high = np.where(has_flush, _straight_high(fmask), -1)
    st_high = _straight_high(rmask)

    key = counts * 13 + ar                                            # order by count, then rank
    order = np.argsort(-key, axis=1)                                  # ranks, best group first
    K = order
    c_sorted = np.take_along_axis(counts, order, axis=1)
    c1, c2 = c_sorted[:, 0], c_sorted[:, 1]

    def top_excluding(excl_cols):
        m = counts > 0
        for col in excl_cols:
            m = m & (ar != col[:, None])
        return np.where(m, ar, -1).max(axis=1)

    def flush_top5():
        bits = (fmask[:, None] >> ar) & 1
        ranks_desc = np.where(bits[:, ::-1] == 1, ar[::-1], -1)
        srt = -np.sort(-ranks_desc, axis=1)
        return srt[:, :5]

    B = 13 ** np.arange(4, -1, -1)
    tb = np.zeros((n, 5), dtype=np.int64)
    cat = np.zeros(n, dtype=np.int64)

    def put(mask, category, cols):
        nonlocal tb, cat
        cat = np.where(mask, category, cat)
        for i, col in enumerate(cols):
            tb[:, i] = np.where(mask, col, tb[:, i])

    zeros = np.zeros(n, dtype=np.int64)
    done = np.zeros(n, bool)
    sf = sf_high >= 0;                 put(sf & ~done, 8, [sf_high, zeros, zeros, zeros, zeros]); done |= sf
    quads = c1 == 4;                   put(quads & ~done, 7, [K[:, 0], top_excluding([K[:, 0]]), zeros, zeros, zeros]); done |= quads
    fh = (c1 == 3) & (c2 >= 2);        put(fh & ~done, 6, [K[:, 0], K[:, 1], zeros, zeros, zeros]); done |= fh
    if has_flush.any():
        ft = flush_top5()
        put(has_flush & ~done, 5, [ft[:, i] for i in range(5)])
    done |= has_flush
    st = st_high >= 0;                 put(st & ~done, 4, [st_high, zeros, zeros, zeros, zeros]); done |= st
    trips = c1 == 3;                   put(trips & ~done, 3, [K[:, 0], K[:, 1], K[:, 2], zeros, zeros]); done |= trips
    two = (c1 == 2) & (c2 == 2);       put(two & ~done, 2, [K[:, 0], K[:, 1], top_excluding([K[:, 0], K[:, 1]]), zeros, zeros]); done |= two
    pair = c1 == 2;                    put(pair & ~done, 1, [K[:, 0], K[:, 1], K[:, 2], K[:, 3], zeros]); done |= pair
    put(~done, 0, [K[:, i] for i in range(5)])
    return cat * 13 ** 5 + (tb * B).sum(axis=1)


# ------------------------------------------------------------------ hand classes and ranges
def hand_classes() -> list[str]:
    out = []
    for i in range(12, -1, -1):
        for j in range(12, -1, -1):
            if i == j:
                out.append(RANKS[i] * 2)
            elif i > j:
                out.append(RANKS[i] + RANKS[j] + "s")
                out.append(RANKS[i] + RANKS[j] + "o")
    return out


@lru_cache(maxsize=None)
def combos(hc: str) -> tuple:
    """All card pairs for a hand class."""
    a, b = RANKS.index(hc[0]), RANKS.index(hc[1])
    if a == b:
        return tuple((a * 4 + x, a * 4 + y) for x, y in combinations(range(4), 2))
    if hc.endswith("s"):
        return tuple((a * 4 + x, b * 4 + x) for x in range(4))
    return tuple((a * 4 + x, b * 4 + y) for x in range(4) for y in range(4) if x != y)


def n_combos(hc: str) -> int:
    return 6 if hc[0] == hc[1] else (4 if hc.endswith("s") else 12)


def top_range(ranking: list[str], pct: float) -> list[str]:
    """The strongest hand classes making up about `pct` of all 1,326 combos."""
    out, total = [], 0
    for hc in ranking:
        if total >= pct / 100 * 1326:
            break
        out.append(hc)
        total += n_combos(hc)
    return out


def range_pct(classes: list[str]) -> float:
    return 100 * sum(n_combos(h) for h in classes) / 1326


# ------------------------------------------------------------------ equity
def equity_vs_range(hero: tuple, villain_classes: list[str], trials: int = 20000, rng=None) -> float:
    """Hero's pot share (ties split) against a villain range, all-in preflop."""
    rng = rng or np.random.default_rng(0)
    hero = np.array(hero)
    vc = np.array([c for hc in villain_classes for c in combos(hc) if hero[0] not in c and hero[1] not in c])
    if not len(vc):
        return np.nan
    v = vc[rng.integers(0, len(vc), trials)]
    keys = rng.random((trials, 52))
    keys[:, hero] = 2.0
    np.put_along_axis(keys, v, 2.0, axis=1)
    board = np.argsort(keys, axis=1)[:, :5]
    h7 = np.concatenate([np.broadcast_to(hero, (trials, 2)), board], axis=1)
    v7 = np.concatenate([v, board], axis=1)
    hs, vs = evaluate7(h7), evaluate7(v7)
    return float(((hs > vs) + 0.5 * (hs == vs)).mean())


def class_equity_vs_range(hc: str, villain_classes: list[str], trials: int = 20000, rng=None) -> float:
    """Average over hero's combos of the class (cards removed from the villain range properly)."""
    rng = rng or np.random.default_rng(0)
    cs = combos(hc)
    per = max(trials // len(cs), 500)
    return float(np.mean([equity_vs_range(c, villain_classes, per, rng) for c in cs]))


def rank_by_strength(trials: int = 6000, seed: int = 1) -> list[str]:
    """All 169 classes ordered by equity against a random hand (a standard, assumption-free strength order)."""
    rng = np.random.default_rng(seed)
    allc = hand_classes()
    eq = {hc: class_equity_vs_range(hc, allc, trials, rng) for hc in allc}
    return sorted(allc, key=lambda h: -eq[h])


if __name__ == "__main__":
    rng = np.random.default_rng(42)
    tests = [("AsAh", ["KK"], 0.82), ("AsKs", ["QQ"], 0.46), ("7c2d", hand_classes(), 0.35), ("AsAh", hand_classes(), 0.85),
             ("JhTh", ["AKo"], 0.41), ("2c2d", ["AKo"], 0.53)]
    for h, vr, expect in tests:
        e = equity_vs_range((card(h[:2]), card(h[2:])), vr, 60000, rng)
        print(f"{h:5} vs {vr[0] if len(vr) == 1 else 'random':6}: {e:.3f}  (known ≈ {expect:.2f})")
