"""Split a symbol's intraday bars into trading days with the arrays the setups need."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict, deque
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .data import IST, OPEN_MIN

MIN_BARS_PER_DAY = {5: 40, 60: 6}   # a full NSE session has 75 five-minute or 7 hourly bars
MAX_GAP_CALENDAR_DAYS = 5           # older "previous day" values are treated as unknown
LOOKBACK = 14                       # days for relative volume and ATR (as in Zarattini et al.)
OPENING_MINUTES = 10                # Yahoo reports zero volume for most 09:15 bars, so it needs 10 minutes
UPSTOX_OPENING_MINUTES = 5          # Upstox includes the 09:15 volume: the paper's 5-minute window works
CORPORATE_ACTION_GAP = 0.20         # an overnight gap beyond +/-20% is treated as a demerger or similar


@dataclass
class DayBars:
    symbol: str
    day: dt.date
    minute: np.ndarray  # bar start, minutes after midnight IST
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray
    vwap: np.ndarray
    prev_high: float
    prev_low: float
    prev_close: float
    bar_min: int = 5
    rvol: float = float("nan")   # opening-window volume / its average over the last 14 days
    atr: float = float("nan")    # 14-day average true range (daily), rupees
    rv_rank: int = 0             # rank of rvol among all symbols that day (1 = highest), 0 = unknown
    open_minutes: int = OPENING_MINUTES  # length of the opening window used for rvol and stocks in play
    gap_break: bool = False      # True on the first day after a suspected corporate action

    @property
    def n(self) -> int:
        return len(self.minute)

    def ts(self, minute: int) -> pd.Timestamp:
        return pd.Timestamp(dt.datetime.combine(self.day, dt.time(int(minute) // 60, int(minute) % 60)), tz=IST)


def session_vwap(h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray) -> np.ndarray:
    typical = (h + l + c) / 3.0
    cum_v = np.cumsum(v)
    cum_pv = np.cumsum(typical * v)
    with np.errstate(divide="ignore", invalid="ignore"):
        vwap = np.where(cum_v > 0, cum_pv / np.where(cum_v > 0, cum_v, 1.0), typical)
    return vwap


def split_days(symbol: str, frame: pd.DataFrame, min_bars: int | None = None,
               keep_partial_last: bool = False, bar_min: int = 5,
               open_minutes: int = OPENING_MINUTES) -> list[DayBars]:
    """One DayBars per session. Days with too few bars (bad data, special sessions) are
    skipped, except the final day when `keep_partial_last` is set (used for live scans).

    An overnight gap beyond CORPORATE_ACTION_GAP (e.g. the Tata Motors demerger, which the data
    does not adjust) is treated as a break: yesterday's levels are unknown that day and the
    14-day volume and range windows start again."""
    if frame is None or frame.empty:
        return []
    if min_bars is None:
        min_bars = MIN_BARS_PER_DAY.get(bar_min, 6)
    out: list[DayBars] = []
    prev: tuple | None = None  # (date, high, low, close) of the last full session
    first_vols: deque = deque(maxlen=LOOKBACK)
    true_ranges: deque = deque(maxlen=LOOKBACK)
    index = frame.index
    all_minutes = (index.hour * 60 + index.minute).to_numpy(dtype=np.int64)
    dates = np.array(index.date)
    cols = {k: frame[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume")}
    # rows are sorted by time, so each date is one contiguous block
    change = np.flatnonzero(np.concatenate([[True], dates[1:] != dates[:-1]]))
    bounds = list(zip(change, np.concatenate([change[1:], [len(dates)]])))
    n_open_bars = max(1, open_minutes // bar_min)
    for k, (a, b) in enumerate(bounds):
        d = dates[a]
        partial = (b - a) < min_bars
        if partial and not (keep_partial_last and k == len(bounds) - 1):
            continue
        minute = all_minutes[a:b]
        o, h, l, c, v = (cols[x][a:b] for x in ("open", "high", "low", "close", "volume"))
        fresh_prev = prev is not None and (d - prev[0]).days <= MAX_GAP_CALENDAR_DAYS
        gap_break = bool(fresh_prev and prev[3] > 0 and abs(o[0] / prev[3] - 1.0) > CORPORATE_ACTION_GAP)
        if gap_break:
            first_vols.clear()
            true_ranges.clear()
            fresh_prev = False
        ph, pl, pc = (prev[1], prev[2], prev[3]) if fresh_prev else (float("nan"),) * 3
        opening = minute < OPEN_MIN + open_minutes
        complete = minute[0] == OPEN_MIN and int(opening.sum()) == n_open_bars
        first_vol = float(v[opening].sum()) if complete else float("nan")
        rvol = float("nan")
        if len(first_vols) == LOOKBACK and np.isfinite(first_vol):
            base = float(np.mean(first_vols))
            rvol = first_vol / base if base > 0 else float("nan")
        atr = float(np.mean(true_ranges)) if len(true_ranges) == LOOKBACK else float("nan")
        out.append(DayBars(symbol, d, minute, o, h, l, c, v, session_vwap(h, l, c, v), ph, pl, pc,
                           bar_min=bar_min, rvol=rvol, atr=atr, open_minutes=open_minutes,
                           gap_break=gap_break))
        if not partial:
            if np.isfinite(first_vol) and first_vol > 0:
                first_vols.append(first_vol)
            day_h, day_l = float(h.max()), float(l.min())
            tr = max(day_h, pc) - min(day_l, pc) if np.isfinite(pc) else day_h - day_l
            true_ranges.append(tr)
            prev = (d, day_h, day_l, float(c[-1]))
    return out


def resample_hourly(frame: pd.DataFrame) -> pd.DataFrame:
    """Build NSE-style hourly bars (09:15, 10:15, ... 15:15) from 5-minute bars."""
    if frame is None or frame.empty:
        return frame
    minute = frame.index.hour * 60 + frame.index.minute
    slot = (minute - OPEN_MIN) // 60
    start = frame.index.normalize() + pd.to_timedelta(OPEN_MIN + slot * 60, unit="min")
    g = frame.groupby(start)
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum()})
    out.index = pd.DatetimeIndex(out.index)
    return out


def rank_relative_volume(days: list[DayBars]) -> None:
    """Rank every symbol's relative volume within each date (1 = most unusual volume)."""
    by_date: dict = defaultdict(list)
    for day in days:
        if np.isfinite(day.rvol):
            by_date[day.day].append(day)
    for group in by_date.values():
        group.sort(key=lambda d: (-d.rvol, d.symbol))
        for rank, day in enumerate(group, start=1):
            day.rv_rank = rank
