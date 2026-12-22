import datetime as dt
import tempfile
import unittest

import numpy as np
import pandas as pd

import helpers  # noqa: F401
from synth import business_days, make_symbol
from ndt import data, dataset, upstox
from ndt.config import DEFAULTS, Workspace, deep_merge, validate
from ndt.data import IST


class LiveDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.tmp.name).ensure()
        self.cfg = validate(deep_merge(DEFAULTS, {"broker": "dhan", "data_source": "upstox"}))
        self.days = business_days(25, start=dt.date(2026, 9, 21))
        self.today = self.days[-1]
        self.frames = {s: make_symbol(i + 1, self.days, price=300 + 50 * i) for i, s in enumerate(("AAA", "BBB"))}
        folder = dataset.history_folder(self.ws, self.cfg)
        for sym, f in self.frames.items():
            data.save_merged(folder, sym, f[f.index.date < self.today], compressed=True)
        self.saved = (upstox.load_master, upstox.intraday)
        upstox.load_master = lambda *a, **k: {"AAA": "K|AAA", "BBB": "K|BBB"}
        dataset._RECENT.clear()
        dataset._CHECKED.clear()
        dataset._INTRADAY.clear()

    def tearDown(self):
        upstox.load_master, upstox.intraday = self.saved
        self.tmp.cleanup()

    def test_today_days_joins_history_and_live_bars(self):
        now = pd.Timestamp(dt.datetime.combine(self.today, dt.time(10, 2, 30)), tz=IST)

        def intraday(key, minutes=5, limiter=None):
            f = self.frames[key.split("|")[1]]
            f = f[(f.index.date == self.today)]
            return f[f.index <= now.floor("5min")]          # includes the forming 10:00 bar
        upstox.intraday = intraday
        days, lags, used = dataset.today_days(self.ws, self.cfg, ["AAA", "BBB"], "5m", now, log=lambda m: None)
        self.assertEqual(used, "upstox")
        self.assertEqual(set(days), {"AAA", "BBB"})
        d = days["AAA"]
        self.assertEqual(d.day, self.today)
        self.assertEqual(int(d.minute[-1]), 9 * 60 + 55)        # the forming bar is dropped
        self.assertEqual(d.open_minutes, 5)
        self.assertTrue(np.isfinite(d.prev_close))
        self.assertTrue(np.isfinite(d.rvol))
        self.assertEqual(sorted(x.rv_rank for x in days.values()), [1, 2])
        self.assertEqual(lags, [0.0, 0.0])

    def test_lag_when_feed_is_behind(self):
        now = pd.Timestamp(dt.datetime.combine(self.today, dt.time(10, 2, 30)), tz=IST)

        def intraday(key, minutes=5, limiter=None):
            f = self.frames[key.split("|")[1]]
            return f[(f.index.date == self.today) & (f.index <= now.floor("5min") - pd.Timedelta(minutes=10))]
        upstox.intraday = intraday
        _, lags, _ = dataset.today_days(self.ws, self.cfg, ["AAA"], "5m", now, log=lambda m: None)
        self.assertEqual(lags, [10.0])

    def test_falls_back_to_yahoo_when_upstox_fails(self):
        now = pd.Timestamp(dt.datetime.combine(self.today, dt.time(10, 2, 30)), tz=IST)

        def broken(key, minutes=5, limiter=None):
            raise upstox.SourceError("down")
        upstox.intraday = broken
        saved_fetch = data.fetch
        data.fetch = lambda syms, period, interval, log=print: ({s: self.frames[s][self.frames[s].index <= now - pd.Timedelta(minutes=5)]
                                                                 for s in syms}, [])
        try:
            days, lags, used = dataset.today_days(self.ws, self.cfg, ["AAA", "BBB"], "5m", now, log=lambda m: None)
        finally:
            data.fetch = saved_fetch
        self.assertEqual(used, "yahoo")
        self.assertEqual(days["AAA"].open_minutes, 10)
        self.assertEqual(days["AAA"].day, self.today)

    def test_hourly_days_from_upstox_are_resampled(self):
        now = pd.Timestamp(dt.datetime.combine(self.today, dt.time(11, 16)), tz=IST)

        def intraday(key, minutes=5, limiter=None):
            f = self.frames[key.split("|")[1]]
            return f[(f.index.date == self.today) & (f.index <= now.floor("5min"))]
        upstox.intraday = intraday
        days, _, _ = dataset.today_days(self.ws, self.cfg, ["AAA"], "1h", now, log=lambda m: None)
        d = days["AAA"]
        self.assertEqual(d.bar_min, 60)
        # 09:15 and 10:15 hours are complete at 11:16; the 11:15 hour is still forming and is left out.
        self.assertEqual([int(m) for m in d.minute], [9 * 60 + 15, 10 * 60 + 15])
        raw = self.frames["AAA"]
        block = raw[(raw.index.date == self.today)].iloc[12:24]      # 10:15 ... 11:10
        self.assertAlmostEqual(d.c[1], block["close"].iloc[-1])
        self.assertAlmostEqual(d.h[1], block["high"].max())


if __name__ == "__main__":
    unittest.main()
