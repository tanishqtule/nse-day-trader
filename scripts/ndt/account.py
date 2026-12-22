"""Replay a stream of trades through YOUR account rules: capital, trades per day, loss limits,
cool-down after a loss, and the weekly and monthly halts from the armour settings.

Signals are taken in the order they could be acted on: market-entry setups at their entry bar,
stop-order setups when the order is placed (right after the opening candle). Signals at the same
moment are ranked by opening relative volume (highest first). A stop order that never fills still
holds a trade slot and cash until it is cancelled, as it would at a broker.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .engine import Rules


def _stream(trades: pd.DataFrame, orders: pd.DataFrame | None) -> pd.DataFrame:
    parts = []
    if trades is not None and not trades.empty:
        t = trades.copy()
        t["filled"] = True
        if "order_minute" not in t:
            t["order_minute"] = t["entry_minute"]
        t["order_minute"] = t["order_minute"].fillna(t["entry_minute"])
        parts.append(t)
    if orders is not None and not orders.empty:
        parts.append(orders.assign(filled=False))
    if not parts:
        return pd.DataFrame()
    s = pd.concat(parts, ignore_index=False, sort=False)
    rank = s["rv_rank"] if "rv_rank" in s else pd.Series(0, index=s.index)
    s["_rank"] = np.where(pd.to_numeric(rank, errors="coerce").fillna(0) > 0,
                          pd.to_numeric(rank, errors="coerce").fillna(0), 10_000)
    return s.sort_values(["date", "order_minute", "_rank", "symbol", "setup_id"], kind="mergesort")


def simulate_account(trades: pd.DataFrame, rules: Rules, cfg: dict,
                     all_days: list | None = None, orders: pd.DataFrame | None = None
                     ) -> tuple[pd.DataFrame, pd.Series]:
    """Take signals in order, skipping any the rules or the cash would not allow.

    Returns (trades actually taken, daily P&L series covering every day in `all_days`)."""
    max_trades = int(cfg["max_trades_per_day"])
    loss_limit = rules.capital * float(cfg["daily_loss_limit_pct"]) / 100.0
    max_consec = int(cfg["max_consecutive_losses"])
    armour = cfg.get("armour", {})
    cooldown = int(armour.get("cooldown_after_loss_min", 0))
    week_limit = rules.capital * float(armour.get("weekly_loss_limit_pct", 1e9)) / 100.0
    month_limit = rules.capital * float(armour.get("monthly_loss_limit_pct", 1e9)) / 100.0
    taken_idx: list = []
    week_pnl: dict = {}
    month_pnl: dict = {}
    stream = _stream(trades, orders)
    if not stream.empty:
        for day, g in stream.groupby("date", sort=True):
            wk = tuple(pd.Timestamp(day).isocalendar()[:2])
            mo = (pd.Timestamp(day).year, pd.Timestamp(day).month)
            if week_pnl.get(wk, 0.0) <= -week_limit or month_pnl.get(mo, 0.0) <= -month_limit:
                continue  # halted for the rest of the week or month
            # open positions and live orders: (release_minute, notional, pnl, symbol, filled)
            open_pos: list[tuple[int, float, float, str, bool]] = []
            realized, consec, count, used = 0.0, 0, 0, 0.0
            last_loss_exit = -10_000
            day_pnl = 0.0
            for idx, row in zip(g.index, g.itertuples(index=False)):
                now = int(row.order_minute)
                still = []
                for pos in sorted(open_pos):
                    if pos[0] <= now:
                        used -= pos[1]
                        if pos[4]:
                            realized += pos[2]
                            consec = consec + 1 if pos[2] < 0 else 0
                            if pos[2] < 0:
                                last_loss_exit = max(last_loss_exit, pos[0])
                        else:
                            count -= 1   # a cancelled order frees its slot
                    else:
                        still.append(pos)
                open_pos = still
                if count >= max_trades or realized <= -loss_limit or consec >= max_consec:
                    continue
                if now < last_loss_exit + cooldown:
                    continue
                if used + float(row.notional) > rules.buying_power + 1e-9:
                    continue
                if any(p[3] == row.symbol for p in open_pos):
                    continue
                filled = bool(row.filled)
                open_pos.append((int(row.exit_minute), float(row.notional), float(row.pnl_net), row.symbol, filled))
                used += float(row.notional)
                count += 1
                if filled:
                    day_pnl += float(row.pnl_net)
                    taken_idx.append(idx)
            week_pnl[wk] = week_pnl.get(wk, 0.0) + day_pnl
            month_pnl[mo] = month_pnl.get(mo, 0.0) + day_pnl
    if trades is None or trades.empty:
        taken = pd.DataFrame(columns=getattr(trades, "columns", []))
    else:
        taken = trades.loc[taken_idx] if taken_idx else trades.iloc[0:0]
    daily = taken.groupby("date")["pnl_net"].sum() if not taken.empty else pd.Series(dtype=float)
    if all_days is not None:
        daily = daily.reindex(sorted(all_days), fill_value=0.0)
    return taken, daily.astype(float)
