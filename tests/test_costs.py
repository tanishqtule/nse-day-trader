import unittest

import helpers  # noqa: F401  (sets sys.path)
from ndt.costs import PRESETS, brokerage, round_trip


class BrokerageTests(unittest.TestCase):
    def test_groww_minimum_fee(self):
        g = PRESETS["groww"]
        self.assertAlmostEqual(brokerage(2000, g), 5.0)      # 0.1% = Rs 2 -> minimum Rs 5
        self.assertAlmostEqual(brokerage(100, g), 2.5)       # minimum is the lower of Rs 5 or 2.5%
        self.assertAlmostEqual(brokerage(10000, g), 10.0)    # 0.1%
        self.assertAlmostEqual(brokerage(50000, g), 20.0)    # capped at Rs 20

    def test_dhan_has_no_minimum(self):
        d = PRESETS["dhan"]
        self.assertAlmostEqual(brokerage(2000, d), 0.6)
        self.assertAlmostEqual(brokerage(200000, d), 20.0)

    def test_groww_round_trip_by_hand(self):
        c = round_trip(2000, 2000, 1, "long", PRESETS["groww"])
        exchange = 4000 * 0.00307 / 100
        sebi = ipft = 4000 * 0.0001 / 100
        gst = 0.18 * (10 + exchange + sebi + ipft)
        expected = 10 + 1 + exchange + sebi + ipft + gst + 2000 * 0.003 / 100  # STT 0.5 rounds to Rs 1
        self.assertAlmostEqual(c["total"], expected, places=6)

    def test_short_trade_taxes_the_right_legs(self):
        d = PRESETS["dhan"]
        c = round_trip(1000, 900, 10, "short", d)   # sell Rs 10,000 first, buy back Rs 9,000
        self.assertAlmostEqual(c["stt"], 3.0)       # 0.025% of the 10,000 sell leg = 2.5, rounded to Rs 3
        self.assertAlmostEqual(c["stamp"], 9000 * 0.003 / 100)  # stamp duty on the 9,000 buy leg

    def test_costs_scale_with_multiplier(self):
        d = PRESETS["dhan"]
        base = round_trip(500, 510, 4, "long", d)["total"]
        self.assertAlmostEqual(round_trip(500, 510, 4, "long", d, cost_mult=1.5)["total"], 1.5 * base)


if __name__ == "__main__":
    unittest.main()
