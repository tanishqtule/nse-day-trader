import datetime as dt
import unittest

import numpy as np
import pandas as pd

import helpers
from ndt import priority
from ndt.account import simulate_account
from ndt.config import DEFAULTS, deep_merge, validate
from ndt.engine import Rules
from ndt.validate import account_replay, pick_rule


def cfg(**over):
    return validate(deep_merge(DEFAULTS, {"capital": 20000, "broker": "dhan", **over}))


def trade(day, minute, symbol, side="long", pnl=10.0, rank=0, mkt=np.nan, setup="s[x=1]", notional=5000.0,
          exit_minute=None, order_minute=None):
    return {"date": day, "symbol": symbol, "family": "s", "fs": "s_long", "setup_id": setup, "side": side,
            "signal_minute": minute - 5, "entry_minute": minute, "exit_minute": exit_minute or minute + 30,
            "notional": notional, "pnl_net": pnl, "r_net": pnl / 100.0, "rv_rank": rank, "mkt_from_open": mkt,
            "order_minute": order_minute if order_minute is not None else minute}


class RuleMaskTests(unittest.TestCase):
    def test_masks(self):
        df = pd.DataFrame([trade(dt.date(2026, 1, 5), 600, "A", "long", rank=3, mkt=0.002),
                           trade(dt.date(2026, 1, 5), 600, "B", "short", rank=20, mkt=0.002),
                           trade(dt.date(2026, 1, 5), 600, "C", "short", rank=0, mkt=-0.004)])
        self.assertEqual(list(priority.allowed(df, "first")), [True, True, True])
        self.assertEqual(list(priority.allowed(df, "in_play", top=10)), [True, False, False])
        self.assertEqual(list(priority.allowed(df, "with_market")), [True, False, True])
        self.assertEqual(list(priority.allowed(df, "in_play_with_market", top=10)), [True, False, False])

    def test_unknown_market_move_is_not_aligned(self):
        df = pd.DataFrame([trade(dt.date(2026, 1, 5), 600, "A", "long", rank=1, mkt=np.nan)])
        self.assertEqual(list(priority.allowed(df, "with_market")), [False])

    def test_candidate_check(self):
        ok, note = priority.candidate_allowed({"side": "short", "rv_rank": 4, "market_from_open": -0.003}, "in_play_with_market")
        self.assertTrue(ok)
        self.assertIn("rank 4", note)
        ok, _ = priority.candidate_allowed({"side": "long", "rv_rank": 4, "market_from_open": -0.003}, "with_market")
        self.assertFalse(ok)


class AccountTests(unittest.TestCase):
    def test_ties_go_to_the_higher_relative_volume(self):
        c = cfg(max_trades_per_day=1)
        r = Rules.from_config(c)
        df = pd.DataFrame([trade(dt.date(2026, 1, 5), 600, "AAA", rank=9, pnl=-5),
                           trade(dt.date(2026, 1, 5), 600, "ZZZ", rank=2, pnl=7)])
        taken, daily = simulate_account(df, r, c)
        self.assertEqual(list(taken["symbol"]), ["ZZZ"])
        self.assertAlmostEqual(daily.sum(), 7)

    def test_unfilled_stop_order_holds_slot_and_cash_until_cancelled(self):
        c = cfg(max_trades_per_day=1, capital=2000)
        r = Rules.from_config(c)
        day = dt.date(2026, 1, 5)
        order = pd.DataFrame([{"date": day, "symbol": "S1", "fs": "s_long", "setup_id": "s[x=1]", "side": "long",
                               "signal_minute": 555, "order_minute": 560, "entry_minute": 560, "exit_minute": 720,
                               "notional": 1800.0, "pnl_net": 0.0, "rv_rank": 1, "mkt_from_open": np.nan}])
        early = pd.DataFrame([trade(day, 600, "S2", pnl=9.0, rank=2, notional=1500.0)])
        taken, daily = simulate_account(early, r, c, orders=order)
        self.assertTrue(taken.empty)                      # the slot was held by the unfilled order
        late = pd.DataFrame([trade(day, 725, "S2", pnl=9.0, rank=2, notional=1500.0)])
        taken, daily = simulate_account(late, r, c, orders=order)
        self.assertEqual(len(taken), 1)                   # freed at 12:00 when the order was cancelled
        self.assertAlmostEqual(daily.sum(), 9.0)

    def test_stop_order_slot_is_taken_when_placed_not_when_filled(self):
        c = cfg(max_trades_per_day=1)
        r = Rules.from_config(c)
        day = dt.date(2026, 1, 5)
        sip = trade(day, 640, "S1", pnl=-4.0, rank=1, order_minute=560)   # placed 09:20, filled 10:40
        orb = trade(day, 600, "S2", pnl=8.0, rank=3)                      # market entry at 10:00
        taken, _ = simulate_account(pd.DataFrame([sip, orb]), r, c)
        self.assertEqual(list(taken["symbol"]), ["S1"])


class RuleSelectionTests(unittest.TestCase):
    def test_pick_rule_prefers_first_on_ties_and_better_rule_otherwise(self):
        c = cfg(max_trades_per_day=1)
        r = Rules.from_config(c)
        days = [dt.date(2026, 1, 5) + dt.timedelta(days=i) for i in range(10)]
        same = pd.DataFrame([trade(d, 600, "A", rank=1, pnl=5.0, mkt=0.01) for d in days])
        rule, _ = pick_rule(same, pd.DataFrame(), r, c)
        self.assertEqual(rule, "first")
        rows = []
        for d in days:
            rows.append(trade(d, 600, "LOSER", rank=30, pnl=-10.0, mkt=0.01))   # first, but not in play
            rows.append(trade(d, 610, "WINNER", rank=2, pnl=10.0, mkt=0.01))
        rule, scores = pick_rule(pd.DataFrame(rows), pd.DataFrame(), r, c)
        self.assertEqual(rule, "in_play")
        self.assertGreater(scores["in_play"], scores["first"])

    def test_a_rule_that_takes_nothing_cannot_win(self):
        # every signal loses and none is in play: 'in play only' would score Rs 0 by taking nothing
        c = cfg(max_trades_per_day=1)
        r = Rules.from_config(c)
        days = [dt.date(2026, 1, 5) + dt.timedelta(days=i) for i in range(15)]
        losers = pd.DataFrame([trade(d, 600, "A", rank=0, pnl=-5.0, mkt=-0.01) for d in days])
        rule, scores = pick_rule(losers, pd.DataFrame(), r, c)
        self.assertEqual(scores["in_play"], 0.0)
        self.assertEqual(rule, "first")

    def test_rule_is_chosen_on_training_days_only(self):
        c = cfg(max_trades_per_day=1)
        r = Rules.from_config(c)
        days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(40)]
        rows = []
        for i, d in enumerate(days):
            good_first = i >= 30                     # the test window flips which signal is better
            rows.append(trade(d, 600, "EARLY", rank=30, pnl=10.0 if good_first else -10.0, mkt=0.01))
            rows.append(trade(d, 610, "INPLAY", rank=2, pnl=-10.0 if good_first else 10.0, mkt=0.01))
        df = pd.DataFrame(rows)
        folds = [{"train_start": str(days[0]), "train_end": str(days[29]), "test_start": str(days[30]),
                  "test_end": str(days[39]), "chosen": "s[x=1]"}]
        out = account_replay(df, None, days, "s_long", folds, r, c)
        self.assertEqual(folds[0]["rule"], "in_play")             # what training said
        self.assertAlmostEqual(out["daily"].sum(), -100.0)        # ...and it costs money out of sample
        self.assertAlmostEqual(out["daily_first"].sum(), 100.0)   # first-come would have done better


if __name__ == "__main__":
    unittest.main()
