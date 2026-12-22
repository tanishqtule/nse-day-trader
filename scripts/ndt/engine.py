"""Trade simulation: realistic fills, Indian costs, integer share sizing, armour filters.

Assumptions, all deliberately conservative:
- Close-based setups: signal on a bar's close; entry at the next bar's open plus adverse slippage.
- Stop-order setups (stocks in play): fill at the trigger price, or at a worse open if the bar
  gaps past it, plus slippage. If the stop is also inside the fill bar, the trade is assumed to
  be stopped out in that bar.
- If the stop and the target are both inside the same bar, the stop is assumed to fill first
  (we cannot see the order of ticks inside a bar).
- A bar that opens beyond the stop fills at that worse open price (gap through the stop).
- Targets fill at the target price, never better.
- Anything still open is closed at the open of the square-off bar.
- A trade is skipped when the pre-trade cost estimate exceeds `max_cost_to_risk` of the rupees
  at risk, exactly as the live ticket would block it.
- Armour: no new entries on a stock's results day or the next trading day, and none while the
  NIFTY 50 index is beyond the market-stress limit from yesterday's close.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .bars import DayBars
from .config import hhmm_to_min
from .costs import BrokerFees, fees_from_config, round_trip
from .setups import Setup, Signal, signals_for_day


@dataclass
class Rules:
    capital: float
    leverage: float
    risk_pct: float
    slip: float                 # fraction per market fill
    min_stop_frac: float
    max_cost_to_risk: float
    first_entry_min: int
    last_entry_min: int
    square_off_min: int
    fees: BrokerFees
    max_price: float | None = None
    bar_min: int = 5

    @classmethod
    def from_config(cls, cfg: dict, suite: str = "5m") -> "Rules":
        if suite == "1h":
            hourly = cfg["hourly"]
            first, last, square = (hourly["first_entry_time"], hourly["last_entry_time"], hourly["square_off_time"])
            bar_min = 60
        else:
            first, last, square = cfg["first_entry_time"], cfg["last_entry_time"], cfg["square_off_time"]
            bar_min = 5
        return cls(
            capital=float(cfg["capital"]),
            leverage=float(cfg["leverage"]),
            risk_pct=float(cfg["risk_per_trade_pct"]),
            slip=float(cfg["slippage_bps"]) / 10000.0,
            min_stop_frac=float(cfg["min_stop_pct"]) / 100.0,
            max_cost_to_risk=float(cfg["max_cost_to_risk"]),
            first_entry_min=hhmm_to_min(first),
            last_entry_min=hhmm_to_min(last),
            square_off_min=hhmm_to_min(square),
            fees=fees_from_config(cfg),
            max_price=cfg.get("max_price"),
            bar_min=bar_min,
        )

    @property
    def buying_power(self) -> float:
        return self.capital * self.leverage

    @property
    def risk_budget(self) -> float:
        return self.capital * self.risk_pct / 100.0


@dataclass
class Filters:
    """Armour checks applied to every entry, in backtests and live."""
    stress_pct: float | None = None                        # e.g. 2.0; None disables
    index_days: dict = field(default_factory=dict)         # date -> DayBars of the NIFTY 50 index
    blackout: dict = field(default_factory=dict)           # symbol -> set of dates to skip

    def is_blackout(self, symbol: str, day) -> bool:
        return day in self.blackout.get(symbol, ())

    def index_move(self, day, minute: int) -> float | None:
        """NIFTY 50 move from yesterday's close, using the last index bar that ended by `minute`."""
        idx = self.index_days.get(day)
        if idx is None or not np.isfinite(idx.prev_close) or idx.prev_close <= 0:
            return None
        done = np.flatnonzero(idx.minute + idx.bar_min <= minute)
        if done.size == 0:
            return None
        return float(idx.c[done[-1]] / idx.prev_close - 1.0)

    def is_stressed(self, day, minute: int) -> bool:
        if not self.stress_pct:
            return False
        move = self.index_move(day, minute)
        return move is not None and abs(move) * 100.0 >= float(self.stress_pct)

    def index_from_open(self, day, minute: int) -> float | None:
        """NIFTY 50 move since today's open, from the last index bar that ended by `minute`."""
        idx = self.index_days.get(day)
        if idx is None or idx.n == 0 or not idx.o[0] > 0:
            return None
        done = np.flatnonzero(idx.minute + idx.bar_min <= minute)
        if done.size == 0:
            return None
        return float(idx.c[done[-1]] / idx.o[0] - 1.0)


def size_position(entry: float, risk_per_share: float, rules: Rules) -> tuple[int, str]:
    if rules.max_price is not None and entry > float(rules.max_price):
        return 0, "above_max_price"
    by_cash = math.floor(rules.buying_power / entry)
    if by_cash < 1:
        return 0, "unaffordable"
    by_risk = math.floor(rules.risk_budget / risk_per_share)
    if by_risk < 1:
        return 0, "stop_too_wide"
    return min(by_cash, by_risk), ""


def _first(mask: np.ndarray):
    hits = np.flatnonzero(mask)
    return int(hits[0]) if hits.size else None


def exit_path(day: DayBars, e: int, side: str, stop: float, target: float | None,
              square_off_min: int, slip: float) -> tuple[int, float, str, int]:
    """Walk forward from the entry bar. Returns (bar index, fill price, reason, exit minute)."""
    m, o, h, l, c = day.minute, day.o, day.h, day.l, day.c
    n = day.n
    bar = day.bar_min
    sgn = 1 if side == "long" else -1
    sq = np.flatnonzero(m[e:] >= square_off_min)
    end = e + int(sq[0]) if sq.size else n
    if end > e:
        so, sh, sl = o[e:end], h[e:end], l[e:end]
        k = end - e
        gap_stop = np.zeros(k, dtype=bool)
        gap_tgt = np.zeros(k, dtype=bool)
        if side == "long":
            stop_hit = sl <= stop
            gap_stop[1:] = so[1:] <= stop
            tgt_hit = sh >= target if target is not None else np.zeros(k, dtype=bool)
            if target is not None:
                gap_tgt[1:] = so[1:] >= target
        else:
            stop_hit = sh >= stop
            gap_stop[1:] = so[1:] >= stop
            tgt_hit = sl <= target if target is not None else np.zeros(k, dtype=bool)
            if target is not None:
                gap_tgt[1:] = so[1:] <= target
        js, jt = _first(stop_hit), _first(tgt_hit)
        if js is not None and (jt is None or js < jt or (js == jt and not gap_tgt[js])):
            j = e + js
            if gap_stop[js]:
                px = min(stop, o[j]) if side == "long" else max(stop, o[j])
                reason = "stop_gap"
            else:
                px, reason = stop, "stop"
            return j, px * (1 - sgn * slip), reason, int(m[j]) + bar
        if jt is not None:
            j = e + jt
            return j, float(target), "target", int(m[j]) + bar
    if end < n:
        return end, o[end] * (1 - sgn * slip), "square_off", int(m[end])
    return n - 1, c[n - 1] * (1 - sgn * slip), "last_bar", int(m[n - 1]) + bar


def stop_entry_fill(day: DayBars, sig: Signal, rules: Rules) -> tuple[int, float] | None:
    """First bar after the signal bar whose range reaches the stop-order level, and the fill."""
    start = sig.sig_idx + 1
    until = min(sig.entry_until_idx if sig.entry_until_idx >= 0 else day.n - 1, day.n - 1)
    for j in range(start, until + 1):
        if day.minute[j] > rules.last_entry_min or day.minute[j] >= rules.square_off_min:
            return None
        if sig.side == "long" and day.h[j] >= sig.entry_level:
            return j, max(sig.entry_level, day.o[j]) * (1 + rules.slip)
        if sig.side == "short" and day.l[j] <= sig.entry_level:
            return j, min(sig.entry_level, day.o[j]) * (1 - rules.slip)
    return None


def simulate_trade(day: DayBars, setup: Setup, sig: Signal, rules: Rules, cost_log: dict | None = None,
                   filters: Filters | None = None):
    side = sig.side
    sgn = 1 if side == "long" else -1
    if sig.entry_mode == "stop":
        fill = stop_entry_fill(day, sig, rules)
        if fill is None:
            return None, "stop_order_not_filled"
        e, entry = fill
        entry = float(entry)
        stop = entry - sgn * sig.stop_dist
        decision_min = int(day.minute[e])           # the order fills during bar e
    else:
        e = sig.sig_idx + 1
        entry = float(day.o[e] * (1 + sgn * rules.slip))
        stop = sig.stop
        decision_min = int(day.minute[e])           # decided at the signal bar's close
    if filters is not None:
        if filters.is_blackout(day.symbol, day.day):
            return None, "results_day"
        if filters.is_stressed(day.day, decision_min):
            return None, "market_stress"
    risk_ps = (entry - stop) * sgn
    if not np.isfinite(risk_ps) or risk_ps <= 0:
        return None, "opened_beyond_stop"
    if risk_ps < entry * rules.min_stop_frac:
        return None, "stop_too_tight"
    qty, why = size_position(entry, risk_ps, rules)
    if qty < 1:
        return None, why
    risk_rs = qty * risk_ps
    est = round_trip(entry, entry, qty, side, rules.fees)["total"]
    if est / risk_rs > rules.max_cost_to_risk:
        if cost_log is not None:
            cost_log.setdefault(setup.fs, []).append(est / risk_rs)
        return None, "costs_too_high"
    target = entry + sgn * sig.target_r * risk_ps if sig.target_r > 0 else None
    j, exit_px, reason, exit_min = exit_path(day, e, side, stop, target, rules.square_off_min, rules.slip)
    costs = round_trip(entry, exit_px, qty, side, rules.fees)["total"]
    pnl_gross = sgn * (exit_px - entry) * qty
    pnl_net = pnl_gross - costs
    sig_end = int(day.minute[sig.sig_idx]) + day.bar_min          # when the decision is made
    mkt = filters.index_from_open(day.day, sig_end) if filters is not None else None
    return {
        "date": day.day,
        "symbol": day.symbol,
        "family": setup.family,
        "fs": setup.fs,
        "setup_id": setup.id,
        "side": side,
        "signal_minute": int(day.minute[sig.sig_idx]),
        "entry_minute": int(day.minute[e]),
        "exit_minute": exit_min,
        "entry": entry,
        "stop": float(stop),
        "target": float(target) if target is not None else float("nan"),
        "exit": float(exit_px),
        "qty": int(qty),
        "risk_ps": float(risk_ps),
        "risk_rs": float(risk_rs),
        "notional": float(qty * entry),
        "exit_notional": float(qty * exit_px),
        "pnl_gross": float(pnl_gross),
        "costs": float(costs),
        "pnl_net": float(pnl_net),
        "r_gross": float(pnl_gross / risk_rs),
        "r_net": float(pnl_net / risk_rs),
        "cost_r": float(costs / risk_rs),
        "reason": reason,
        "rv_rank": int(day.rv_rank),
        "mkt_from_open": float(mkt) if mkt is not None else float("nan"),
        "order_minute": sig_end if sig.entry_mode == "stop" else int(day.minute[e]),
    }, ""


def unfilled_order(day: DayBars, setup: Setup, sig: Signal, rules: Rules,
                   filters: Filters | None = None) -> dict | None:
    """A stocks-in-play stop order that never filled. It still tied up a trade slot and cash until
    it was cancelled, which the account replay needs to know. None if it would not have been placed."""
    sig_end = int(day.minute[sig.sig_idx]) + day.bar_min
    if filters is not None and (filters.is_blackout(day.symbol, day.day) or filters.is_stressed(day.day, sig_end)):
        return None
    if not (np.isfinite(sig.entry_level) and np.isfinite(sig.stop_dist) and sig.stop_dist > 0):
        return None
    qty, _ = size_position(sig.entry_level, sig.stop_dist, rules)
    if qty < 1:
        return None
    risk_rs = qty * sig.stop_dist
    if round_trip(sig.entry_level, sig.entry_level, qty, sig.side, rules.fees)["total"] / risk_rs > rules.max_cost_to_risk:
        return None
    until = sig.entry_until_idx if 0 <= sig.entry_until_idx < day.n else day.n - 1
    mkt = filters.index_from_open(day.day, sig_end) if filters is not None else None
    return {"date": day.day, "symbol": day.symbol, "family": setup.family, "fs": setup.fs, "setup_id": setup.id,
            "side": sig.side, "signal_minute": int(day.minute[sig.sig_idx]), "order_minute": sig_end,
            "entry_minute": sig_end, "exit_minute": int(day.minute[until]) + day.bar_min,
            "notional": float(qty * sig.entry_level), "pnl_net": 0.0, "rv_rank": int(day.rv_rank),
            "mkt_from_open": float(mkt) if mkt is not None else float("nan"), "filled": False}


TRADE_COLUMNS = [
    "date", "symbol", "family", "fs", "setup_id", "side", "signal_minute", "entry_minute",
    "exit_minute", "entry", "stop", "target", "exit", "qty", "risk_ps", "risk_rs", "notional",
    "exit_notional", "pnl_gross", "costs", "pnl_net", "r_gross", "r_net", "cost_r", "reason",
    "rv_rank", "mkt_from_open", "order_minute",
]
ORDER_COLUMNS = ["date", "symbol", "family", "fs", "setup_id", "side", "signal_minute", "order_minute",
                 "entry_minute", "exit_minute", "notional", "pnl_net", "rv_rank", "mkt_from_open", "filled"]


def backtest(days: list[DayBars], setups: list[Setup], rules: Rules,
             filters: Filters | None = None, orders_out: list | None = None) -> tuple[pd.DataFrame, Counter, dict]:
    """Simulate every setup on every day.

    Returns (trades, skipped counts keyed by (family_side, reason), and for trades blocked by
    costs the cost-to-risk ratios keyed by family_side). If `orders_out` is a list, stop orders
    that were placed but never filled are appended to it (for the account replay)."""
    records: list[dict] = []
    skipped: Counter = Counter()
    cost_log: dict = {}
    for day in days:
        sigs = signals_for_day(day, setups, rules.first_entry_min, rules.last_entry_min)
        for setup, sig in sigs.items():
            rec, why = simulate_trade(day, setup, sig, rules, cost_log, filters)
            if rec is None:
                skipped[(setup.fs, why)] += 1
                if why == "stop_order_not_filled" and orders_out is not None:
                    order = unfilled_order(day, setup, sig, rules, filters)
                    if order is not None:
                        orders_out.append(order)
            else:
                records.append(rec)
    trades = pd.DataFrame.from_records(records, columns=TRADE_COLUMNS)
    if not trades.empty:
        trades = trades.sort_values(["date", "entry_minute", "symbol", "setup_id"]).reset_index(drop=True)
    return trades, skipped, cost_log
