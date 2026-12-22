import unittest

import numpy as np
import pandas as pd

import helpers
from synth import business_days, make_symbol
from ndt.bars import split_days
from ndt.config import DEFAULTS, deep_merge, validate
from ndt.engine import Rules, backtest
from ndt.setups import build_grid
from ndt.stats import day_bootstrap
from ndt.validate import BLOCKED, TRADABLE, evaluate_all, make_folds


def run(drift: float, n_symbols: int = 24, n_days: int = 60, **over):
    cfg = validate(deep_merge(DEFAULTS, {"capital": 20000, "broker": "dhan", **over}))
    rules = Rules.from_config(cfg)
    days_list = business_days(n_days)
    days = []
    for i in range(n_symbols):
        days += split_days(f"S{i:02d}", make_symbol(500 + i, days_list, price=200 + 15 * i, orb_drift=drift))
    trades, _, cost_log = backtest(days, build_grid(), rules)
    return evaluate_all(trades, sorted({d.day for d in days}), cfg, rules, cost_log)


class GateTests(unittest.TestCase):
    def test_noise_is_never_tradable(self):
        res = run(0.0)
        verdicts = {fs: r["verdict"] for fs, r in res.items() if fs != "random_baseline"}
        self.assertNotIn(TRADABLE, verdicts.values(), verdicts)
        self.assertLess(res["random_baseline"]["summary"]["mean_r"], 0)  # costs make coin flips lose

    def test_planted_edge_is_found(self):
        res = run(0.0012)
        self.assertEqual(res["orb_long"]["verdict"], TRADABLE)
        self.assertEqual(res["orb_short"]["verdict"], TRADABLE)
        self.assertTrue(res["orb_long"]["current_pick"].startswith("orb_long["))

    def test_tiny_account_on_expensive_broker_is_blocked(self):
        res = run(0.0012, n_symbols=8, capital=2000, broker="groww")
        self.assertEqual(res["orb_long"]["verdict"], BLOCKED)
        self.assertGreater(res["orb_long"]["median_cost_to_risk"], 0.25)

    def test_blocked_note_matches_the_cost_multiple(self):
        from ndt.setups import gated_family_sides
        cfg = validate(deep_merge(DEFAULTS, {"capital": 2000, "broker": "groww"}))
        rules = Rules.from_config(cfg)
        sides = gated_family_sides("5m")
        log = {fs: [0.8, 0.8, 0.8] for fs in sides}
        log[sides[0]] = [1.5, 1.5]
        trades =pd.DataFrame(columns=["fs", "family", "date", "r_net", "r_gross", "cost_rs", "pnl_rs"])
        res = evaluate_all(trades, [], cfg, rules, log)
        self.assertIn("loses money even when it hits a 1R target", res[sides[0]]["note"])
        self.assertIn("keeps only 0.2R", res[sides[1]]["note"])
        self.assertIn("loses 1.8R", res[sides[1]]["note"])


class FoldAndBootstrapTests(unittest.TestCase):
    def test_folds_never_overlap_train_and_test(self):
        days = list(range(47))
        folds = make_folds(days, 30, 5)
        self.assertEqual(len(folds), 4)
        for train, test in folds:
            self.assertEqual(len(train), 30)
            self.assertTrue(max(train) < min(test))
        self.assertEqual(folds[-1][1], [45, 46])

    def test_day_bootstrap_is_reproducible(self):
        tr = pd.DataFrame({"date": np.repeat(np.arange(20), 3), "r_net": np.linspace(-1, 1, 60)})
        a = day_bootstrap(tr, 500, seed=3)
        b = day_bootstrap(tr, 500, seed=3)
        self.assertTrue(np.array_equal(a, b))
        self.assertAlmostEqual(float(np.median(a)), float(tr["r_net"].mean()), delta=0.15)


if __name__ == "__main__":
    unittest.main()
