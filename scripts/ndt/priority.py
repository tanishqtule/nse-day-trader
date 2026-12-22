"""Which signals the account takes when a setup fires more often than the account can trade.

The account takes at most `max_trades_per_day` trades, so on busy days most signals are skipped.
Taking simply the first ones ("first") is one rule. The others only use information known at the
moment of the signal, so they could be followed live:

- in_play: only stocks among today's most unusual opening volumes (rank known by 09:20-09:25).
- with_market: longs only while the NIFTY 50 is above today's open, shorts only while below.
- in_play_with_market: both.

Within any rule, signals at the same moment are ranked by opening relative volume (highest first).

The rule is chosen walk-forward: on each training window the rule whose account replay made the
most money is picked, then used on the next unseen window. So the gain or loss from choosing a
rule shows up in the out-of-sample account result, not just in hindsight.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

RULES = ("first", "in_play", "with_market", "in_play_with_market")
LABELS = {
    "first": "first signals of the day",
    "in_play": "stocks in play only (top opening volume)",
    "with_market": "with the market only (NIFTY 50 direction since the open)",
    "in_play_with_market": "stocks in play, with the market",
}


def in_play(rv_rank, top: int):
    rank = np.asarray(rv_rank, dtype=float)
    return (rank > 0) & (rank <= top)


def with_market(side, mkt_from_open):
    move = np.asarray(mkt_from_open, dtype=float)
    long = np.asarray(side) == "long"
    ok = np.where(long, move > 0, move < 0)
    return ok & np.isfinite(move)


def allowed(trades: pd.DataFrame, rule: str, top: int = 10) -> np.ndarray:
    """Boolean mask of trades a rule lets through (all True for 'first')."""
    n = len(trades)
    if n == 0 or rule == "first":
        return np.ones(n, dtype=bool)
    rank = trades["rv_rank"] if "rv_rank" in trades else np.zeros(n)
    move = trades["mkt_from_open"] if "mkt_from_open" in trades else np.full(n, np.nan)
    if rule == "in_play":
        return in_play(rank, top)
    if rule == "with_market":
        return with_market(trades["side"], move)
    if rule == "in_play_with_market":
        return in_play(rank, top) & with_market(trades["side"], move)
    raise ValueError(f"unknown priority rule {rule}")


def candidate_allowed(cand: dict, rule: str, top: int = 10) -> tuple[bool, str]:
    """Live version for one ticket candidate."""
    if rule == "first":
        return True, LABELS[rule]
    rank = cand.get("rv_rank") or 0
    move = cand.get("market_from_open")
    ok_play = bool(in_play([rank], top)[0])
    ok_mkt = move is not None and bool(with_market([cand["side"]], [move])[0])
    if rule == "in_play":
        ok = ok_play
    elif rule == "with_market":
        ok = ok_mkt
    else:
        ok = ok_play and ok_mkt
    detail = []
    if rule in ("in_play", "in_play_with_market"):
        detail.append(f"opening-volume rank {rank or 'unknown'} (needs top {top})")
    if rule in ("with_market", "in_play_with_market"):
        detail.append("NIFTY 50 " + (f"{move * 100:+.2f}% since the open" if move is not None else "move unknown"))
    return ok, f"{LABELS[rule]}: " + ", ".join(detail)
