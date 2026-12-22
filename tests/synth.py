"""Synthetic 5-minute NSE-like data for tests. Not market data."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

IST = "Asia/Kolkata"
BAR_STARTS = [9 * 60 + 15 + 5 * k for k in range(75)]  # 09:15 ... 15:25


def business_days(n: int, start: dt.date = dt.date(2026, 1, 5)) -> list[dt.date]:
    days, d = [], start
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    return days


def make_symbol(seed: int, days: list[dt.date], price: float = 500.0, bar_vol: float = 0.0015,
                orb_drift: float = 0.0, orb_minutes: int = 15) -> pd.DataFrame:
    """Random-walk bars. With orb_drift > 0, price keeps moving in the direction of the first
    opening-range breakout for the next 24 bars (a planted edge for testing the gate)."""
    rng = np.random.default_rng(seed)
    rows, stamps = [], []
    px = price
    n_or = orb_minutes // 5
    for d in days:
        px *= float(np.exp(rng.normal(0, 0.008)))  # overnight gap
        hi_or, lo_or, direction, drift_left = -np.inf, np.inf, 0, 0
        for k, start in enumerate(BAR_STARTS):
            drift = direction * orb_drift if drift_left > 0 else 0.0
            ret = rng.normal(drift, bar_vol)
            o = px
            c = o * float(np.exp(ret))
            wig = abs(rng.normal(0, bar_vol * 0.6))
            h = max(o, c) * (1 + wig)
            l = min(o, c) * (1 - abs(rng.normal(0, bar_vol * 0.6)))
            vol = float(rng.integers(20_000, 60_000) * (2.0 if k < 6 or k > 68 else 1.0))
            rows.append((o, h, l, c, vol))
            stamps.append(pd.Timestamp(dt.datetime.combine(d, dt.time(start // 60, start % 60)), tz=IST))
            if drift_left > 0:
                drift_left -= 1
            if k < n_or:
                hi_or, lo_or = max(hi_or, h), min(lo_or, l)
            elif direction == 0 and orb_drift > 0:
                if c > hi_or:
                    direction, drift_left = 1, 24
                elif c < lo_or:
                    direction, drift_left = -1, 24
            px = c
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=pd.DatetimeIndex(stamps))
