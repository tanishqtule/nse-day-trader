import dataclasses
import unittest

import numpy as np

import helpers
from helpers import make_day
from synth import business_days, make_symbol
from ndt.bars import split_days
from ndt.setups import build_grid, orb_trigger, signals_for_day


def truncate(day, k):
    return dataclasses.replace(day, minute=day.minute[:k], o=day.o[:k], h=day.h[:k], l=day.l[:k],
                               c=day.c[:k], v=day.v[:k], vwap=day.vwap[:k])


class LookAheadTests(unittest.TestCase):
    """Adding future bars must never change a signal that was already decided."""

    def test_signals_do_not_change_when_future_bars_appear(self):
        days = business_days(8)
        grid = [s for s in build_grid() if s.family != "random_baseline"]
        r = helpers.rules()
        checked = 0
        for seed in range(6):
            frame = make_symbol(seed, days, orb_drift=0.0008 if seed % 2 else 0.0)
            for day in split_days(f"S{seed}", frame)[1:]:
                full = signals_for_day(day, grid, r.first_entry_min, r.last_entry_min)
                for k in range(10, day.n, 7):
                    part = signals_for_day(truncate(day, k), grid, r.first_entry_min, r.last_entry_min)
                    for setup, sig in part.items():
                        self.assertIn(setup, full)
                        self.assertEqual(full[setup].sig_idx, sig.sig_idx)
                        self.assertAlmostEqual(full[setup].stop, sig.stop)
                        checked += 1
                    for setup, sig in full.items():
                        if sig.sig_idx + 1 < k:
                            self.assertIn(setup, part)
        self.assertGreater(checked, 100)


class OrbTests(unittest.TestCase):
    def test_first_close_above_range_is_the_signal(self):
        closes = [100, 101, 100.5, 100.8, 101.6, 102, 103] + [102] * 60
        highs = [100.2, 101.2, 100.9, 100.9, 101.7, 102.1, 103.1] + [102.1] * 60
        lows = [99.8, 100.4, 100.2, 100.5, 100.7, 101.5, 102.5] + [101.9] * 60
        day = make_day(closes, highs=highs, lows=lows)
        k, hi, lo = orb_trigger(day, "long", 15)
        self.assertEqual(hi, 101.2)
        self.assertEqual(lo, 99.8)
        self.assertEqual(k, 4)  # 09:35 bar closes at 101.6 > 101.2

    def test_missing_opening_bar_means_no_signal(self):
        day = make_day([100, 101, 102, 103, 104], start_min=9 * 60 + 20)
        self.assertIsNone(orb_trigger(day, "long", 15))


if __name__ == "__main__":
    unittest.main()
