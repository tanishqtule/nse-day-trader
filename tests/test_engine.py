import unittest

import numpy as np

import helpers
from helpers import make_day
from ndt.engine import exit_path, simulate_trade, size_position
from ndt.setups import Setup, Signal

SQ = 15 * 60 + 5


def day_from(bars):
    """bars: list of (open, high, low, close) starting 09:15."""
    o, h, l, c = (np.array(x, dtype=float) for x in zip(*bars))
    return make_day(c, opens=o, highs=h, lows=l)


class ExitTests(unittest.TestCase):
    def test_stop_and_target_in_same_bar_assumes_stop(self):
        day = day_from([(100, 100.5, 99.5, 100)] * 3 + [(100, 102, 98, 100)] + [(100, 100.2, 99.8, 100)] * 80)
        j, px, reason, _ = exit_path(day, 3, "long", stop=99.0, target=101.0, square_off_min=SQ, slip=0.0)
        self.assertEqual((j, reason, px), (3, "stop", 99.0))

    def test_gap_through_stop_fills_at_worse_open(self):
        day = day_from([(100, 100.5, 99.5, 100)] * 4 + [(97, 97.5, 96.5, 97)] + [(97, 97.2, 96.8, 97)] * 80)
        j, px, reason, _ = exit_path(day, 2, "long", stop=99.0, target=None, square_off_min=SQ, slip=0.001)
        self.assertEqual(reason, "stop_gap")
        self.assertAlmostEqual(px, 97 * 0.999)

    def test_gap_beyond_target_fills_at_target_not_better(self):
        day = day_from([(100, 100.5, 99.5, 100)] * 4 + [(104, 104.5, 103.5, 104)] + [(104, 104.2, 103.8, 104)] * 80)
        j, px, reason, _ = exit_path(day, 2, "long", stop=99.0, target=102.0, square_off_min=SQ, slip=0.0)
        self.assertEqual((reason, px), ("target", 102.0))

    def test_short_side_mirrors(self):
        day = day_from([(100, 100.5, 99.5, 100)] * 3 + [(100, 101.5, 98.5, 100)] + [(100, 100.2, 99.8, 100)] * 80)
        _, px, reason, _ = exit_path(day, 3, "short", stop=101.0, target=99.0, square_off_min=SQ, slip=0.0)
        self.assertEqual((reason, px), ("stop", 101.0))

    def test_square_off_at_open_of_square_off_bar(self):
        bars = [(100 + k * 0.01, 100.2 + k * 0.01, 99.9 + k * 0.01, 100 + k * 0.01) for k in range(75)]
        day = day_from(bars)
        j, px, reason, minute = exit_path(day, 5, "long", stop=90.0, target=None, square_off_min=SQ, slip=0.0)
        self.assertEqual(reason, "square_off")
        self.assertEqual(minute, SQ)
        self.assertAlmostEqual(px, day.o[j])


class SizingAndCostTests(unittest.TestCase):
    def test_qty_limited_by_cash_then_by_risk(self):
        r = helpers.rules(capital=2000, broker="dhan")
        self.assertEqual(size_position(400.0, 1.0, r), (5, ""))        # cash allows 5, risk would allow 20
        self.assertEqual(size_position(100.0, 10.0, r), (2, ""))       # risk Rs 20 / Rs 10 per share
        self.assertEqual(size_position(2500.0, 5.0, r)[1], "unaffordable")
        self.assertEqual(size_position(50.0, 30.0, r)[1], "stop_too_wide")

    def test_cost_cap_blocks_small_groww_trade(self):
        bars = [(100, 100.3, 99.9, 100.2)] * 3 + [(100.2, 101, 100.1, 100.9)] + [(101, 101.1, 100.9, 101)] * 70
        day = day_from(bars)
        setup = Setup("orb", "long", (("or_minutes", 15), ("stop", "mid"), ("target_r", 1.0)))
        sig = Signal(3, "long", 100.5, 1.0)
        rec, why = simulate_trade(day, setup, sig, helpers.rules(capital=2000, broker="groww"))
        self.assertIsNone(rec)
        self.assertEqual(why, "costs_too_high")
        rec, why = simulate_trade(day, setup, sig, helpers.rules(capital=2000, broker="dhan", max_cost_to_risk=1.0))
        self.assertIsNotNone(rec)
        self.assertAlmostEqual(rec["pnl_net"], rec["pnl_gross"] - rec["costs"])


if __name__ == "__main__":
    unittest.main()
