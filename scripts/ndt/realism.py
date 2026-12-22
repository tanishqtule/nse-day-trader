"""Tests that match how you actually trade. They run on every setup's out-of-sample trades.

1. Late entries. You place orders by hand, so you get in a minute or two after a signal, while
   the backtest enters at the next bar's open. This test re-runs a sample of the out-of-sample
   trades on 1-minute bars: on time, 1 minute late and 2 minutes late. Stop and target stay at the
   ticket's prices and the share count stays the same, as they would for you. If the price has
   already gone through the stop or the target by the time you get in, you skip the trade (0R).
   The difference between late and on time is what the delay costs per trade; the gate needs the
   setup to stay profitable after that cost. Stocks-in-play entries are stop orders you place in
   advance, so they are not delayed.
2. Few lucky days. If the profit comes from a handful of days, it is a lottery ticket, not an
   edge. The gate needs the setup to stay profitable without its 3 best days.
3. Up days vs down days. The same trades split by whether the NIFTY 50 closed up or down that
   day. A setup that only makes money on falling days needs you to know in advance which days
   will fall. Reported, not gated.
4. Slippage limit. The slippage per fill at which the average trade stops making money, next to
   the 0.02% the backtest assumes. Reported, not gated.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .bars import DayBars, split_days
from .costs import round_trip
from .engine import Rules, exit_path

STOP_ORDER_FAMILIES = {"stocks_in_play"}


# ---- 2. few lucky days ---------------------------------------------------------------------------

def lucky_days(oos: pd.DataFrame, k: int = 3) -> dict:
    """How much of the out-of-sample result came from the k best days, and what is left without them."""
    if oos is None or oos.empty:
        return {}
    daily = oos.groupby("date")["r_net"].sum()
    best = list(daily.nlargest(min(k, len(daily))).index)
    rest = oos[~oos["date"].isin(best)]
    total = float(daily.sum())
    best_sum = float(daily.loc[best].sum())
    mean_without = float(rest["r_net"].mean()) if len(rest) else float("nan")
    return {
        "k": int(k),
        "best_days": [str(d) for d in best],
        "best_days_r": best_sum,
        "total_r": total,
        "share_of_total": best_sum / total if total > 0 else float("nan"),
        "trades_without": int(len(rest)),
        "mean_r_without": mean_without,
        "total_r_without": float(rest["r_net"].sum()) if len(rest) else 0.0,
        "passes": bool(len(rest) > 0 and mean_without > 0),
    }


def account_lucky_days(daily_rs: pd.Series, k: int = 3) -> dict:
    """The same question for the account replay, in rupees."""
    if daily_rs is None or len(daily_rs) == 0:
        return {}
    best = daily_rs.nlargest(min(k, len(daily_rs)))
    return {"k": int(k), "best_days_rs": float(best.sum()), "total_rs": float(daily_rs.sum()),
            "total_rs_without": float(daily_rs.sum() - best.sum())}


# ---- 3. up days vs down days ---------------------------------------------------------------------

def day_direction(index_days: dict) -> dict:
    """date -> 'up' or 'down' (NIFTY 50 close vs the previous close)."""
    out = {}
    for d, idx in (index_days or {}).items():
        if idx is not None and idx.n and np.isfinite(idx.prev_close) and idx.prev_close > 0:
            out[d] = "up" if idx.c[-1] >= idx.prev_close else "down"
    return out


def regime_split(oos: pd.DataFrame, direction: dict) -> dict:
    if oos is None or oos.empty or not direction:
        return {}
    lab = oos["date"].map(direction)
    out = {}
    for name in ("up", "down"):
        sub = oos[lab == name]
        out[name] = {"trades": int(len(sub)), "days": int(sub["date"].nunique()),
                     "mean_r": float(sub["r_net"].mean()) if len(sub) else float("nan"),
                     "total_r": float(sub["r_net"].sum()) if len(sub) else 0.0}
    out["unknown"] = int(lab.isna().sum())
    up, down = out["up"]["total_r"], out["down"]["total_r"]
    if up > 0 >= down:
        out["note"] = "made money only on days the NIFTY 50 rose"
    elif down > 0 >= up:
        out["note"] = "made money only on days the NIFTY 50 fell"
    elif up > 0 and down > 0:
        out["note"] = "made money on both up and down days"
    else:
        out["note"] = "lost money on both up and down days"
    return out


# ---- 4. slippage limit ---------------------------------------------------------------------------

def slippage_limit(oos: pd.DataFrame, rules: Rules) -> dict:
    """Slippage per market fill (basis points) at which the average trade breaks even.

    Entries and stop or square-off exits pay slippage; target exits are limit orders and do not.
    P&L falls linearly as slippage rises, so the break-even point is exact for these trades."""
    model = rules.slip * 1e4
    if oos is None or oos.empty:
        return {"model_bps": model}
    exit_notional = np.where(oos["reason"].to_numpy() == "target", 0.0, oos["exit_notional"].to_numpy(dtype=float))
    r_per_bp = (oos["notional"].to_numpy(dtype=float) + exit_notional) / 1e4 / oos["risk_rs"].to_numpy(dtype=float)
    mean_r = float(oos["r_net"].mean())
    unit = float(np.mean(r_per_bp))
    if unit <= 0:
        return {"model_bps": model}
    return {"model_bps": model, "r_per_bp": unit,
            "breakeven_bps": model + mean_r / unit if mean_r > 0 else None,
            "already_losing": mean_r <= 0}


# ---- 1. late entries -----------------------------------------------------------------------------

def sample_trades(oos: pd.DataFrame, n: int) -> pd.DataFrame:
    """Market-entry trades spread evenly over the whole period (deterministic)."""
    if oos is None or oos.empty:
        return oos
    market = oos[~oos["family"].isin(STOP_ORDER_FAMILIES)].sort_values(["date", "entry_minute", "symbol"])
    if len(market) <= n:
        return market
    pick = np.unique(np.linspace(0, len(market) - 1, n).round().astype(int))
    return market.iloc[pick]


def minute_day(symbol: str, frame: pd.DataFrame | None, day) -> DayBars | None:
    if frame is None or frame.empty:
        return None
    sub = frame[np.array(frame.index.date) == day]
    if len(sub) < 100:      # a full session has 375 one-minute bars
        return None
    days = split_days(symbol, sub, min_bars=100, bar_min=1, open_minutes=5)
    return days[0] if days else None


def replay_late(trade, day1: DayBars, delay: int, rules: Rules) -> tuple[float | None, str]:
    """Net R of one trade entered `delay` minutes after the backtest's entry time, on 1-minute bars.

    The ticket's stop, target and share count are kept. R is measured against the ticket's risk."""
    side = trade.side
    sgn = 1 if side == "long" else -1
    start = int(trade.entry_minute) + int(delay)
    idx = np.flatnonzero(day1.minute >= start)
    if idx.size == 0:
        return None, "no_bar"
    e = int(idx[0])
    if int(day1.minute[e]) - start > 5 or int(day1.minute[e]) >= rules.square_off_min:
        return None, "no_bar"
    entry = float(day1.o[e]) * (1 + sgn * rules.slip)
    stop = float(trade.stop)
    target = float(trade.target) if np.isfinite(trade.target) else None
    if sgn * (entry - stop) <= 0:
        return 0.0, "through_stop"          # the ticket would block it: price already beyond the stop
    if target is not None and sgn * (target - entry) <= 0:
        return 0.0, "through_target"        # the move already happened without you
    _j, exit_px, reason, _m = exit_path(day1, e, side, stop, target, rules.square_off_min, rules.slip)
    qty = int(trade.qty)
    costs = round_trip(entry, exit_px, qty, side, rules.fees)["total"]
    pnl = sgn * (exit_px - entry) * qty - costs
    return float(pnl / float(trade.risk_rs)), reason


def late_entry(oos: pd.DataFrame, minute_bars, rules: Rules, delays=(1, 2), sample: int = 300,
               log=print) -> dict:
    """Re-run up to `sample` out-of-sample trades on 1-minute bars, on time and late.

    `minute_bars(symbol, day)` returns that day's 1-minute bars (or None). Returns the per-trade
    cost of each delay and the out-of-sample average adjusted for it."""
    picked = sample_trades(oos, sample)
    out: dict = {"delays": list(delays), "sampled": int(len(picked)) if picked is not None else 0}
    if picked is None or picked.empty:
        out["skipped_reason"] = "no market-entry trades to test"
        return out
    frames: dict = {}
    rows = []
    for t in picked.itertuples(index=False):
        key = (t.symbol, t.date)
        if key not in frames:
            try:
                frames[key] = minute_day(t.symbol, minute_bars(t.symbol, t.date), t.date)
            except Exception as exc:   # network or parsing trouble: count it as missing data
                log(f"  1-minute bars for {t.symbol} {t.date} failed: {exc}")
                frames[key] = None
        day1 = frames[key]
        if day1 is None:
            continue
        base, why0 = replay_late(t, day1, 0, rules)
        if base is None:
            continue
        row = {"r0": base, "why0": why0, "model_r": float(t.r_net)}
        ok = True
        for d in delays:
            r, why = replay_late(t, day1, d, rules)
            if r is None:
                ok = False
                break
            row[f"r{d}"], row[f"why{d}"] = r, why
        if ok:
            rows.append(row)
    out["tested"] = len(rows)
    out["coverage"] = len(rows) / len(picked)
    if len(rows) < max(20, int(0.5 * len(picked))):
        out["skipped_reason"] = f"1-minute bars found for only {len(rows)} of {len(picked)} sampled trades"
        return out
    df = pd.DataFrame(rows)
    oos_mean = float(oos["r_net"].mean())
    out["on_time_1m_mean_r"] = float(df["r0"].mean())
    out["model_mean_r_sample"] = float(df["model_r"].mean())
    out["by_delay"] = {}
    for d in delays:
        diff = df[f"r{d}"] - df["r0"]
        se = float(diff.std(ddof=1) / math.sqrt(len(diff))) if len(diff) > 1 else float("nan")
        skipped = int(df[f"why{d}"].isin(["through_stop", "through_target"]).sum())
        out["by_delay"][str(d)] = {"mean_r": float(df[f"r{d}"].mean()), "cost_r": float(diff.mean()),
                                    "cost_se": se, "skipped": skipped,
                                    "adjusted_mean_r": oos_mean + float(diff.mean())}
    worst = out["by_delay"][str(max(delays))]
    out["gate_delay"] = int(max(delays))
    out["passes"] = bool(worst["adjusted_mean_r"] > 0)
    return out
