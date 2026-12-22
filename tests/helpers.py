"""Shared test helpers."""
import datetime as dt
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, HERE)

from ndt.bars import DayBars, session_vwap  # noqa: E402
from ndt.config import DEFAULTS, deep_merge, validate  # noqa: E402
from ndt.engine import Rules  # noqa: E402


def make_day(closes, opens=None, highs=None, lows=None, start_min=9 * 60 + 15, symbol="TEST",
             day=dt.date(2026, 3, 2), prev=(float("nan"),) * 3, volume=1000.0) -> DayBars:
    c = np.asarray(closes, dtype=float)
    o = np.asarray(opens if opens is not None else np.concatenate([[c[0]], c[:-1]]), dtype=float)
    h = np.asarray(highs if highs is not None else np.maximum(o, c), dtype=float)
    l = np.asarray(lows if lows is not None else np.minimum(o, c), dtype=float)
    v = np.full(len(c), volume)
    minute = start_min + 5 * np.arange(len(c), dtype=np.int64)
    return DayBars(symbol, day, minute, o, h, l, c, v, session_vwap(h, l, c, v), *prev)


def rules(**over) -> Rules:
    return Rules.from_config(validate(deep_merge(DEFAULTS, over)))
