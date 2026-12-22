import datetime as dt
import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

import helpers
from synth import business_days, make_symbol
from ndt import realism
from ndt.bars import split_days
from ndt.config import DEFAULTS, deep_merge, validate
from ndt.engine import Rules, backtest
from ndt.setups import build_grid
from ndt.validate import PROMISING, TRADABLE, evaluate_all

IST = "Asia/Kolkata"


def oos_frame(rows):
    """rows: (date, r_net) -> a minimal out-of-sample trade frame."""
    return pd.DataFrame({"date": [d for d, _ in rows], "r_net": [r for _, r in rows],
                         "pnl_net": [r * 20 for _, r in rows]})


class LuckyDaysTests(unittest.TestCase):
    def test_profit_from_three_days_fails(self):
        days = business_days(20)
        rows = [(d, -0.2) for d in days for _ in range(3)]
        rows += [(days[0], 6.0), (days[5], 5.0), (days[9], 4.0)]
        res = realism.lucky_days(oos_frame(rows), 3)
        self.assertFalse(res["passes"])
        self.assertGreater(res["share_of_total"], 1.0)        # more than the whole profit
        self.assertEqual(len(res["best_days"]), 3)

    def test_steady_profit_passes(self):
        rows = [(d, 0.1) for d in business_days(30) for _ in range(2)]
        res = realism.lucky_days(oos_frame(rows), 3)
        self.assertTrue(res["passes"])
        self.assertAlmostEqual(res["mean_r_without"], 0.1)

    def test_account_version_in_rupees(self):
        s = pd.Series([50.0, -10.0, -10.0, 5.0])
        res = realism.account_lucky_days(s, 2)
        self.assertAlmostEqual(res["total_rs_without"], -20.0)


class RegimeAndSlippageTests(unittest.TestCase):
    def test_regime_split_notes_one_sided_profit(self):
        d1, d2 = dt.date(2026, 3, 2), dt.date(2026, 3, 3)
        direction = {d1: "up", d2: "down"}
        oos = oos_frame([(d1, -0.5), (d1, -0.3), (d2, 1.0)])
        res = realism.regime_split(oos, direction)
        self.assertEqual(res["up"]["trades"], 2)
        self.assertAlmostEqual(res["down"]["mean_r"], 1.0)
        self.assertIn("fell", res["note"])

    def test_day_direction_from_index_bars(self):
        up = helpers.make_day([100, 101], prev=(99.0, 98.0, 99.5))
        down = helpers.make_day([100, 99], prev=(101.0, 99.0, 100.5), day=dt.date(2026, 3, 3))
        self.assertEqual(realism.day_direction({up.day: up, down.day: down}),
                         {up.day: "up", down.day: "down"})

    def test_breakeven_slippage_is_exact(self):
        oos = pd.DataFrame({"r_net": [0.1, 0.1], "notional": [1000.0, 1000.0], "exit_notional": [1000.0, 1000.0],
                            "risk_rs": [10.0, 10.0], "reason": ["stop", "square_off"]})
        res = realism.slippage_limit(oos, helpers.rules())
        # 0.02R per basis point (2,000 rupees of fills / 1e4 / 10 rupees of risk), 0.1R of edge -> 5 bp more
        self.assertAlmostEqual(res["r_per_bp"], 0.02)
        self.assertAlmostEqual(res["breakeven_bps"], 2.0 + 5.0)

    def test_targets_pay_no_exit_slippage(self):
        oos = pd.DataFrame({"r_net": [0.1], "notional": [1000.0], "exit_notional": [1000.0],
                            "risk_rs": [10.0], "reason": ["target"]})
        self.assertAlmostEqual(realism.slippage_limit(oos, helpers.rules())["r_per_bp"], 0.01)


def minute_frame(day, path, start=9 * 60 + 15):
    """1-minute bars following `path` (one close per minute); open = previous close."""
    closes = np.asarray(path, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    idx = pd.DatetimeIndex([pd.Timestamp(dt.datetime.combine(day, dt.time((start + k) // 60, (start + k) % 60)), tz=IST)
                            for k in range(len(closes))])
    return pd.DataFrame({"open": opens, "high": np.maximum(opens, closes), "low": np.minimum(opens, closes),
                         "close": closes, "volume": 1000.0}, index=idx)


class LateEntryTests(unittest.TestCase):
    day = dt.date(2026, 3, 2)

    def trade(self, **over):
        base = dict(symbol="TEST", date=self.day, side="long", entry_minute=10 * 60, stop=99.0, target=float("nan"),
                    qty=10, risk_rs=10.0, r_net=0.5, family="orb")
        base.update(over)
        return SimpleNamespace(**base)

    def test_rising_price_makes_late_entries_worse(self):
        # flat to 10:00, then +0.05 a minute until the close
        path = [100.0] * 45 + list(100.0 + 0.05 * np.arange(1, 331))
        d1 = realism.minute_day("TEST", minute_frame(self.day, path), self.day)
        rules = helpers.rules(broker="dhan")
        r0, _ = realism.replay_late(self.trade(), d1, 0, rules)
        r2, why = realism.replay_late(self.trade(), d1, 2, rules)
        self.assertGreater(r0, r2)                      # two minutes later costs about 0.1 rupee a share
        self.assertAlmostEqual((r0 - r2) * 10.0 / 10, 0.1, delta=0.02)
        self.assertEqual(why, "square_off")

    def test_target_already_hit_means_skipped(self):
        path = [100.0] * 45 + [100.0, 102.5, 102.6] + [102.6] * 327
        d1 = realism.minute_day("TEST", minute_frame(self.day, path), self.day)
        r, why = realism.replay_late(self.trade(target=102.0), d1, 2, helpers.rules(broker="dhan"))
        self.assertEqual((r, why), (0.0, "through_target"))

    def test_price_through_stop_means_skipped(self):
        path = [100.0] * 45 + [100.0, 98.5, 98.4] + [98.4] * 327
        d1 = realism.minute_day("TEST", minute_frame(self.day, path), self.day)
        r, why = realism.replay_late(self.trade(), d1, 2, helpers.rules(broker="dhan"))
        self.assertEqual((r, why), (0.0, "through_stop"))

    def test_no_minute_data_is_reported_not_guessed(self):
        oos = pd.DataFrame([vars(self.trade())] * 30)
        res = realism.late_entry(oos, lambda s, d: None, helpers.rules(), sample=30, log=lambda m: None)
        self.assertNotIn("passes", res)
        self.assertIn("1-minute bars found for only 0", res["skipped_reason"])

    def test_stop_order_setups_are_not_delayed(self):
        oos = pd.DataFrame([vars(self.trade(family="stocks_in_play"))] * 30)
        self.assertTrue(realism.sample_trades(oos, 10).empty)

    def test_sample_is_spread_over_time_and_repeatable(self):
        days = business_days(100)
        oos = pd.DataFrame({"date": days, "entry_minute": 600, "symbol": "A", "family": "orb"})
        a, b = realism.sample_trades(oos, 10), realism.sample_trades(oos, 10)
        self.assertEqual(list(a["date"]), list(b["date"]))
        self.assertEqual(a["date"].iloc[0], days[0])
        self.assertEqual(a["date"].iloc[-1], days[-1])


class GateIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = validate(deep_merge(DEFAULTS, {"capital": 20000, "broker": "dhan"}))
        cls.cfg, cls.rules = cfg, Rules.from_config(cfg)
        days_list = business_days(60)
        days = []
        for i in range(24):
            days += split_days(f"S{i:02d}", make_symbol(500 + i, days_list, price=200 + 15 * i, orb_drift=0.0012))
        cls.trades, _, cls.cost_log = backtest(days, build_grid(), cls.rules)
        cls.uniq = sorted({d.day for d in days})

    def run_with(self, fn):
        return evaluate_all(self.trades, self.uniq, self.cfg, self.rules, self.cost_log, late_entry_fn=fn)

    def test_planted_edge_needs_the_late_entry_test_to_be_tradable(self):
        self.assertEqual(self.run_with(lambda fs, oos: {"passes": True})["orb_long"]["verdict"], TRADABLE)
        res = self.run_with(lambda fs, oos: {"skipped_reason": "no 1-minute bars"})
        self.assertEqual(res["orb_long"]["verdict"], PROMISING)
        self.assertIsNone(res["orb_long"]["checks"]["survives_late_entry"])
        self.assertEqual(self.run_with(lambda fs, oos: {"passes": False})["orb_long"]["verdict"], PROMISING)

    def test_realism_results_and_drift_baseline_are_kept(self):
        r = self.run_with(lambda fs, oos: {"passes": True})["orb_long"]
        self.assertTrue(r["checks"]["not_few_lucky_days"])
        self.assertIn("breakeven_bps", r["realism"]["slippage"])
        self.assertEqual(len(r["oos_r"]), r["summary"]["n"])


if __name__ == "__main__":
    unittest.main()
