"""Intraday setups, in two suites.

5m suite (5-minute bars, about 60 days of history):
  orb, vwap_pullback, prevday_breakout decide on a bar's close and enter at the next bar's open.
  stocks_in_play follows Zarattini, Barbon & Aziz (2024): trade only the stocks with the most
  unusual opening volume, in the direction of the first 5-minute candle, with a stop order at that
  candle's high or low and a stop sized from the 14-day ATR.
1h suite (hourly bars, about 3 years of history):
  orb60 and fh_momentum use the first trading hour.

Setups only look at bars up to and including the signal bar (plus yesterday's high, low, close,
and earlier days' volume and ranges), so they never use future information.
tests/test_setups.py checks this.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass

import numpy as np

from .bars import DayBars
from .data import OPEN_MIN

ORB_LAST_SIGNAL = 12 * 60            # 5m breakout bar must start by 12:00
VWAP_FIRST, VWAP_LAST = 10 * 60, 14 * 60
PREV_FIRST, PREV_LAST = 9 * 60 + 30, 13 * 60
SIP_LAST_TRIGGER = 12 * 60           # unfilled stocks-in-play stop orders are cancelled at 12:00
SIP_MIN_RVOL = 1.0                   # relative volume must be at least 100% (as in the paper)
ORB60_LAST_SIGNAL = 12 * 60 + 15     # hourly breakout bar must start by 12:15
STOP_BUFFER = 0.0005                 # stops sit 0.05% beyond the signal bar's extreme
RANDOM_WINDOW = {5: (10 * 60, 14 * 60), 60: (10 * 60 + 15, 12 * 60 + 15)}
RANDOM_STOP = {5: 0.005, 60: 0.01}

SUITES = {
    "5m": {"bar_min": 5, "interval": "5m", "families": ("orb", "vwap_pullback", "prevday_breakout", "stocks_in_play")},
    "1h": {"bar_min": 60, "interval": "1h", "families": ("orb60", "fh_momentum")},
}
GATED_FAMILIES = SUITES["5m"]["families"]  # kept for backwards compatibility

DESCRIPTIONS = {
    "orb": "Opening range breakout: the first 5-minute close above the high (long) or below the "
           "low (short) of the first 15 or 30 minutes. Stop at the range middle or far side.",
    "vwap_pullback": "VWAP pullback: price has closed on one side of VWAP for 30-60 minutes, dips "
                     "to touch VWAP and closes back on the trend side. Stop beyond that bar.",
    "prevday_breakout": "Previous-day breakout: a fresh 5-minute close above yesterday's high "
                        "(long) or below yesterday's low (short). Stop beyond the breakout bar.",
    "stocks_in_play": "Stocks in play (after Zarattini, Barbon & Aziz 2024): only the 5 or 10 stocks with the "
                      "most unusual opening volume, in the direction of the opening candle, entered by a stop "
                      "order at its high or low. Stop 10-50% of the 14-day ATR from the fill. Uses the paper's "
                      "first 5 minutes with Upstox data; with Yahoo data it needs 10 minutes, because Yahoo "
                      "reports zero volume for most 09:15 bars.",
    "orb60": "First-hour breakout (hourly bars, about 3 years): the first hourly close beyond the first "
             "hour's range. Stop at the range middle or far side; exit by 14:15.",
    "fh_momentum": "First-hour momentum (hourly bars, about 3 years): if the move from yesterday's close "
                   "to 10:15 exceeds 0.5% or 1%, trade in that direction from 10:15, stop beyond the "
                   "first hour's extreme, exit by 14:15. Related to Gao et al. (2018) intraday momentum.",
    "random_baseline": "Coin-flip entries at a random time with a fixed stop and 1R target. Not a "
                       "strategy: it shows what costs alone do to a trade with no edge.",
}


@dataclass(frozen=True)
class Setup:
    family: str
    side: str
    params: tuple = ()

    def get(self, key, default=None):
        return dict(self.params).get(key, default)

    @property
    def fs(self) -> str:
        return f"{self.family}_{self.side}"

    @property
    def id(self) -> str:
        inner = ",".join(f"{k}={v}" for k, v in self.params)
        return f"{self.fs}[{inner}]"


@dataclass
class Signal:
    sig_idx: int                 # bar whose close produced the decision
    side: str
    stop: float                  # absolute stop price (NaN when stop_dist is used)
    target_r: float              # 0 means no target: hold until the stop or the square-off time
    entry_mode: str = "next_open"    # "next_open" or "stop" (stop order at entry_level)
    entry_level: float = float("nan")
    stop_dist: float = float("nan")  # stop distance from the actual fill (stop-order setups)
    entry_until_idx: int = -1        # last bar in which a stop order may still fill


def _p(**kw) -> tuple:
    return tuple(sorted(kw.items()))


def suite_of(family: str) -> str:
    for name, spec in SUITES.items():
        if family in spec["families"]:
            return name
    return "5m"


def gated_family_sides(suite: str) -> list[str]:
    return [f"{fam}_{side}" for fam in SUITES[suite]["families"] for side in ("long", "short")]


def build_grid(include_baseline: bool = True, suite: str = "5m") -> list[Setup]:
    grid: list[Setup] = []
    for side in ("long", "short"):
        if suite == "5m":
            for or_minutes in (15, 30):
                for stop in ("mid", "far"):
                    for target_r in (1.0, 1.5, 2.0, 0.0):
                        grid.append(Setup("orb", side, _p(or_minutes=or_minutes, stop=stop, target_r=target_r)))
            for trend_bars in (6, 12):
                for target_r in (1.0, 1.5, 2.0):
                    grid.append(Setup("vwap_pullback", side, _p(trend_bars=trend_bars, target_r=target_r)))
            for target_r in (1.0, 1.5, 2.0, 0.0):
                grid.append(Setup("prevday_breakout", side, _p(target_r=target_r)))
            for top_n in (5, 10):
                for atr_stop in (0.1, 0.25, 0.5):
                    for target_r in (0.0, 2.0):
                        grid.append(Setup("stocks_in_play", side, _p(top_n=top_n, atr_stop=atr_stop, target_r=target_r)))
        elif suite == "1h":
            for stop in ("mid", "far"):
                for target_r in (1.0, 2.0, 0.0):
                    grid.append(Setup("orb60", side, _p(stop=stop, target_r=target_r)))
            for threshold in (0.005, 0.01):
                for target_r in (1.5, 0.0):
                    grid.append(Setup("fh_momentum", side, _p(threshold=threshold, target_r=target_r)))
        else:
            raise ValueError(f"unknown suite {suite}")
    if include_baseline:
        grid.append(Setup("random_baseline", "both", _p(target_r=1.0)))
    return grid


def setup_from_id(setup_id: str) -> Setup:
    for suite in SUITES:
        for s in build_grid(suite=suite):
            if s.id == setup_id:
                return s
    raise KeyError(f"unknown setup id {setup_id}")


# ---- triggers -------------------------------------------------------------------------------

def orb_trigger(day: DayBars, side: str, or_minutes: int, last_signal: int = ORB_LAST_SIGNAL):
    m = day.minute
    if day.n == 0 or m[0] != OPEN_MIN:
        return None
    in_range = m < OPEN_MIN + or_minutes
    if int(in_range.sum()) != max(1, or_minutes // day.bar_min):
        return None
    hi, lo = float(day.h[in_range].max()), float(day.l[in_range].min())
    after = np.flatnonzero(~in_range)
    cond = day.c[after] > hi if side == "long" else day.c[after] < lo
    hits = after[cond]
    if hits.size == 0 or m[hits[0]] > last_signal:
        return None
    return int(hits[0]), hi, lo


def vwap_trigger(day: DayBars, side: str, trend_bars: int):
    n = day.n
    if n <= trend_bars:
        return None
    c, l, h, vw, m = day.c, day.l, day.h, day.vwap, day.minute
    trend = (c > vw) if side == "long" else (c < vw)
    csum = np.concatenate([[0], np.cumsum(trend.astype(np.int64))])
    i = np.arange(n)
    count = np.zeros(n, dtype=np.int64)
    ok = i >= trend_bars
    count[ok] = csum[i[ok]] - csum[i[ok] - trend_bars]
    if side == "long":
        touch = (l <= vw) & (c > vw)
    else:
        touch = (h >= vw) & (c < vw)
    cond = ok & (count == trend_bars) & touch & (m >= VWAP_FIRST) & (m <= VWAP_LAST)
    hits = np.flatnonzero(cond)
    if hits.size == 0:
        return None
    k = int(hits[0])
    if side == "long":
        stop = min(l[k], vw[k]) * (1 - STOP_BUFFER)
    else:
        stop = max(h[k], vw[k]) * (1 + STOP_BUFFER)
    return k, float(stop)


def prevday_trigger(day: DayBars, side: str):
    level = day.prev_high if side == "long" else day.prev_low
    if not np.isfinite(level) or day.n < 2:
        return None
    c, m = day.c, day.minute
    before = np.concatenate([[day.prev_close], c[:-1]])
    if side == "long":
        cond = (c > level) & (before <= level)
    else:
        cond = (c < level) & (before >= level)
    cond &= (m >= PREV_FIRST) & (m <= PREV_LAST)
    hits = np.flatnonzero(cond)
    if hits.size == 0:
        return None
    k = int(hits[0])
    stop = day.l[k] * (1 - STOP_BUFFER) if side == "long" else day.h[k] * (1 + STOP_BUFFER)
    return k, float(stop)


def sip_trigger(day: DayBars, side: str, top_n: int):
    """Stocks in play: the opening candle's direction picks the side; a stop order sits at its extreme.

    The opening candle is day.open_minutes long: 5 minutes as in the paper when the data carries
    the 09:15 volume (Upstox), 10 minutes with Yahoo data, whose 09:15 bars mostly show zero volume."""
    k = max(1, day.open_minutes // 5)          # bars in the opening candle
    if day.bar_min != 5 or day.n < k or day.minute[0] != OPEN_MIN or day.minute[k - 1] != OPEN_MIN + 5 * (k - 1):
        return None
    if not (np.isfinite(day.rvol) and day.rvol >= SIP_MIN_RVOL and 0 < day.rv_rank <= top_n):
        return None
    if not (np.isfinite(day.atr) and day.atr > 0):
        return None
    o0, ck = day.o[0], day.c[k - 1]
    if side == "long" and not ck > o0:
        return None
    if side == "short" and not ck < o0:
        return None
    level = float(day.h[:k].max()) if side == "long" else float(day.l[:k].min())
    until = np.flatnonzero(day.minute <= SIP_LAST_TRIGGER)
    return k - 1, level, int(until[-1]) if until.size else k - 1


def fh_momentum_trigger(day: DayBars, side: str, threshold: float):
    if day.n == 0 or day.minute[0] != OPEN_MIN or not np.isfinite(day.prev_close) or day.prev_close <= 0:
        return None
    r1 = day.c[0] / day.prev_close - 1.0
    if side == "long" and r1 >= threshold:
        return 0, float(day.l[0]) * (1 - STOP_BUFFER)
    if side == "short" and r1 <= -threshold:
        return 0, float(day.h[0]) * (1 + STOP_BUFFER)
    return None


def random_trigger(day: DayBars):
    lo, hi = RANDOM_WINDOW.get(day.bar_min, RANDOM_WINDOW[5])
    cand = np.flatnonzero((day.minute >= lo) & (day.minute <= hi))
    if cand.size == 0:
        return None
    rng = np.random.default_rng(zlib.crc32(f"{day.symbol}|{day.day.isoformat()}".encode()))
    k = int(rng.choice(cand))
    side = "long" if rng.random() < 0.5 else "short"
    px = day.c[k]
    frac = RANDOM_STOP.get(day.bar_min, 0.005)
    stop = px * (1 - frac) if side == "long" else px * (1 + frac)
    return k, side, float(stop)


def entry_window_ok(day: DayBars, sig_idx: int, first_entry_min: int, last_entry_min: int,
                    live: bool = False) -> bool:
    e = sig_idx + 1
    if e >= day.n:
        if not (live and sig_idx == day.n - 1):
            return False
        entry_min = int(day.minute[sig_idx]) + day.bar_min  # live: the entry bar is the one starting now
    else:
        if day.minute[e] - day.minute[sig_idx] > 2 * day.bar_min:  # data gap: next bar is not really next
            return False
        entry_min = int(day.minute[e])
    return first_entry_min <= entry_min <= last_entry_min


def signals_for_day(day: DayBars, setups: list[Setup], first_entry_min: int,
                    last_entry_min: int, live: bool = False) -> dict[Setup, Signal]:
    memo: dict = {}
    out: dict[Setup, Signal] = {}
    for s in setups:
        sig = None
        if s.family in ("orb", "orb60"):
            or_minutes = int(s.get("or_minutes", 60))
            last_signal = ORB_LAST_SIGNAL if s.family == "orb" else ORB60_LAST_SIGNAL
            key = (s.family, s.side, or_minutes)
            if key not in memo:
                memo[key] = orb_trigger(day, s.side, or_minutes, last_signal)
            t = memo[key]
            if t is not None:
                k, hi, lo = t
                if s.get("stop") == "mid":
                    stop = (hi + lo) / 2.0
                else:
                    stop = lo if s.side == "long" else hi
                sig = Signal(k, s.side, float(stop), float(s.get("target_r")))
        elif s.family == "vwap_pullback":
            key = ("vwap", s.side, s.get("trend_bars"))
            if key not in memo:
                memo[key] = vwap_trigger(day, s.side, int(s.get("trend_bars")))
            t = memo[key]
            if t is not None:
                sig = Signal(t[0], s.side, t[1], float(s.get("target_r")))
        elif s.family == "prevday_breakout":
            key = ("prev", s.side)
            if key not in memo:
                memo[key] = prevday_trigger(day, s.side)
            t = memo[key]
            if t is not None:
                sig = Signal(t[0], s.side, t[1], float(s.get("target_r")))
        elif s.family == "stocks_in_play":
            key = ("sip", s.side, s.get("top_n"))
            if key not in memo:
                memo[key] = sip_trigger(day, s.side, int(s.get("top_n")))
            t = memo[key]
            if t is not None:
                k, level, until = t
                sig = Signal(k, s.side, float("nan"), float(s.get("target_r")), entry_mode="stop",
                             entry_level=level, stop_dist=float(s.get("atr_stop")) * day.atr,
                             entry_until_idx=until)
        elif s.family == "fh_momentum":
            key = ("fhm", s.side, s.get("threshold"))
            if key not in memo:
                memo[key] = fh_momentum_trigger(day, s.side, float(s.get("threshold")))
            t = memo[key]
            if t is not None:
                sig = Signal(t[0], s.side, t[1], float(s.get("target_r")))
        elif s.family == "random_baseline":
            t = random_trigger(day)
            if t is not None:
                sig = Signal(t[0], t[1], t[2], float(s.get("target_r")))
        else:
            raise ValueError(f"unknown family {s.family}")
        if sig is None:
            continue
        if sig.entry_mode == "stop":
            # Stop orders go in right after the first candle; the engine checks each fill's time.
            if day.n > 1 or live:
                out[s] = sig
        elif entry_window_ok(day, sig.sig_idx, first_entry_min, last_entry_min, live):
            out[s] = sig
    return out
