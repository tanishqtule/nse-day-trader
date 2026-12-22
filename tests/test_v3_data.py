import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

import helpers  # noqa: F401  (sets the import path)
from synth import business_days, make_symbol
from ndt import membership, upstox
from ndt.bars import resample_hourly, split_days
from ndt.data import IST, load_cached
from ndt.setups import sip_trigger
from ndt.universe import NIFTY50_FALLBACK


def candles_payload(day: dt.date, n: int = 75, start_px: float = 100.0) -> dict:
    rows = []
    for k in range(n):
        t = pd.Timestamp(dt.datetime.combine(day, dt.time(9, 15)), tz=IST) + pd.Timedelta(minutes=5 * k)
        px = start_px + k * 0.1
        rows.append([t.isoformat(), px, px + 0.2, px - 0.2, px + 0.05, 1000 + k, 0])
    return {"status": "success", "data": {"candles": list(reversed(rows))}}   # Upstox sends newest first


class UpstoxParsingTests(unittest.TestCase):
    def test_parse_candles_sorts_and_keeps_session(self):
        f = upstox.parse_candles(json.dumps(candles_payload(dt.date(2026, 10, 23))))
        self.assertEqual(len(f), 75)
        self.assertTrue(f.index.is_monotonic_increasing)
        self.assertEqual(str(f.index.tz), IST)
        self.assertEqual((f.index[0].hour, f.index[0].minute), (9, 15))
        self.assertEqual(f["volume"].iloc[0], 1000)   # the 09:15 volume is kept (Yahoo usually shows 0)

    def test_error_status_raises(self):
        with self.assertRaises(upstox.SourceError):
            upstox.parse_candles({"status": "error", "errors": []})

    def test_month_windows_cover_range_without_overlap(self):
        w = upstox.month_windows(dt.date(2022, 1, 1), dt.date(2026, 10, 26))
        self.assertEqual(len(w), 58)
        self.assertEqual(w[0], (dt.date(2022, 1, 1), dt.date(2022, 1, 31)))
        self.assertEqual(w[1][0], dt.date(2022, 2, 1))
        self.assertEqual(w[-1], (dt.date(2026, 10, 1), dt.date(2026, 10, 26)))
        for (a, b), (c, _) in zip(w, w[1:]):
            self.assertEqual(c, b + dt.timedelta(days=1))

    def test_instrument_key_handles_renames_and_index(self):
        master = {"LTM": "NSE_EQ|INE214T01019", "TMPV": "NSE_EQ|INE155A01022"}
        self.assertEqual(upstox.instrument_key("LTIM", master), "NSE_EQ|INE214T01019")
        self.assertEqual(upstox.instrument_key("TATAMOTORS", master), "NSE_EQ|INE155A01022")
        self.assertEqual(upstox.instrument_key("^NSEI", master), "NSE_INDEX|Nifty 50")
        self.assertIsNone(upstox.instrument_key("NOPE", master))

    def test_rate_limiter_spaces_requests(self):
        t = [0.0]
        slept = []

        def sleep(s):
            slept.append(s)
            t[0] += s
        lim = upstox.RateLimiter(per_sec=2, per_min=3, per_30min=100, clock=lambda: t[0], sleep=sleep)
        for _ in range(4):
            lim.wait()
        self.assertGreaterEqual(t[0], 60.0)   # the 4th request waits for the per-minute window
        self.assertTrue(all(s > 0 for s in slept))

    def test_update_cache_resumes_by_month(self):
        calls = []

        def fake_get(url, limiter=None, **kw):
            calls.append(url)
            to_date = url.rstrip("/").split("/")[-2]
            day = dt.date.fromisoformat(to_date)
            while day.weekday() >= 5:
                day -= dt.timedelta(days=1)
            return json.dumps(candles_payload(day)).encode()
        original = upstox._get
        upstox._get = fake_get
        try:
            with tempfile.TemporaryDirectory() as tmp:
                master = {"AAA": "NSE_EQ|X1"}
                res = upstox.update_cache(Path(tmp), ["AAA", "ZZZ"], master, dt.date(2026, 8, 1), dt.date(2026, 10, 26),
                                          today=dt.date(2026, 10, 27), log=lambda m: None, workers=2)
                self.assertEqual(res["missing"], ["ZZZ"])
                self.assertEqual(len(calls), 3)
                frame = load_cached(Path(tmp), "AAA")
                self.assertEqual(len(set(frame.index.date)), 3)
                self.assertTrue((Path(tmp) / "AAA.csv.gz").exists())
                calls.clear()
                upstox.update_cache(Path(tmp), ["AAA"], master, dt.date(2026, 8, 1), dt.date(2026, 10, 26),
                                    today=dt.date(2026, 10, 27), log=lambda m: None)
                self.assertEqual(len(calls), 1)            # finished months are not fetched again
                self.assertIn("2026-10-01", calls[0])      # only the current month
        finally:
            upstox._get = original


class MembershipTests(unittest.TestCase):
    def setUp(self):
        self.m = membership.Membership(NIFTY50_FALLBACK)

    def test_always_fifty_members(self):
        for d in (dt.date(2022, 1, 3), dt.date(2023, 7, 12), dt.date(2024, 9, 30), dt.date(2026, 10, 26)):
            self.assertEqual(len(self.m.members_on(d)), 50, d)

    def test_changes_take_effect_on_their_date(self):
        self.assertIn("IOC", self.m.members_on(dt.date(2022, 3, 30)))
        self.assertNotIn("IOC", self.m.members_on(dt.date(2022, 3, 31)))
        self.assertIn("APOLLOHOSP", self.m.members_on(dt.date(2022, 3, 31)))
        self.assertIn("LTM", self.m.members_on(dt.date(2024, 1, 2)))
        self.assertNotIn("LTM", self.m.members_on(dt.date(2023, 7, 12)))
        self.assertNotIn("LTM", self.m.members_on(dt.date(2024, 9, 30)))
        self.assertIn("WIPRO", self.m.members_on(dt.date(2026, 9, 29)))
        self.assertIn("BSE", self.m.members_on(dt.date(2026, 9, 30)))

    def test_all_since_includes_removed_members(self):
        everyone = set(self.m.all_since(dt.date(2022, 1, 1)))
        self.assertTrue({"IOC", "SHREECEM", "UPL", "DIVISLAB", "LTM", "BPCL", "BRITANNIA", "WIPRO"} <= everyone)
        self.assertEqual(len(everyone), 61)

    def test_stale_when_live_list_differs(self):
        changed = [s for s in NIFTY50_FALLBACK if s != "BSE"] + ["NEWCO"]
        m = membership.Membership(NIFTY50_FALLBACK, latest=changed)
        self.assertTrue(m.stale)
        self.assertIn("NEWCO", m.members_on(dt.date(2026, 11, 2)))
        self.assertIn("BSE", m.members_on(dt.date(2026, 10, 20)))


class BarsTests(unittest.TestCase):
    def test_resample_hourly_matches_nse_slots(self):
        days = business_days(2)
        frame = make_symbol(3, days)
        hourly = resample_hourly(frame)
        first = hourly[hourly.index.date == days[0]]
        self.assertEqual([t.strftime("%H:%M") for t in first.index],
                         ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"])
        block = frame[(frame.index.date == days[0])].iloc[:12]
        self.assertAlmostEqual(first["high"].iloc[0], block["high"].max())
        self.assertAlmostEqual(first["volume"].iloc[0], block["volume"].sum())
        self.assertAlmostEqual(first["open"].iloc[0], block["open"].iloc[0])

    def test_corporate_action_gap_restarts_lookbacks(self):
        days = business_days(20)
        frame = make_symbol(4, days)
        cut = frame.index.date >= days[16]
        frame.loc[cut, ["open", "high", "low", "close"]] *= 0.6     # a demerger-like 40% drop
        out = split_days("X", frame)
        by_day = {d.day: d for d in out}
        self.assertTrue(by_day[days[16]].gap_break)
        self.assertTrue(np.isnan(by_day[days[16]].prev_close))
        self.assertTrue(np.isnan(by_day[days[16]].atr))
        self.assertTrue(np.isfinite(by_day[days[15]].atr))
        self.assertFalse(by_day[days[17]].gap_break)
        self.assertTrue(np.isfinite(by_day[days[17]].prev_close))

    def test_sip_uses_five_minute_candle_with_upstox_data(self):
        days = business_days(16)
        frame = make_symbol(5, days)
        d5 = split_days("X", frame, open_minutes=5)[-1]
        d10 = split_days("X", frame, open_minutes=10)[-1]
        for d in (d5, d10):
            d.rv_rank, d.rvol = 1, 2.0
        side5 = "long" if d5.c[0] > d5.o[0] else "short"
        t5 = sip_trigger(d5, side5, 10)
        self.assertIsNotNone(t5)
        self.assertEqual(t5[0], 0)                              # decided at the close of the 09:15 bar
        self.assertEqual(t5[1], d5.h[0] if side5 == "long" else d5.l[0])
        side10 = "long" if d10.c[1] > d10.o[0] else "short"
        t10 = sip_trigger(d10, side10, 10)
        self.assertEqual(t10[0], 1)                             # decided at the close of the 09:20 bar
        self.assertIsNone(sip_trigger(d5, "short" if side5 == "long" else "long", 10))


if __name__ == "__main__":
    unittest.main()
