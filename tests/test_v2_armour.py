"""Tests for the v2 armour: halts, cool-down, account limits, tick sizes, cut-off validation, events."""
import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

import pandas as pd

import helpers
from ndt import armour, journal
from ndt.account import simulate_account
from ndt.config import DEFAULTS, Workspace, deep_merge, validate
from ndt.costs import round_to_tick, tick_size
from ndt.events import blackout_dates, next_business_day

IST = "Asia/Kolkata"


def jrow(i, day, pnl, exit_at, mode="paper", rule_break=0, status="closed"):
    return {"id": i, "opened_at": f"{day}T10:00:00+05:30", "mode": mode, "suite": "5m", "date": day, "symbol": f"S{i}",
            "fs": "orb_long", "setup_id": "x", "side": "long", "qty": 1, "entry_mode": "market", "entry": 100.0,
            "stop": 99.0, "target_r": 0.0, "entry_minute": 600, "status": status, "exit": 100.0 + pnl,
            "exit_at": exit_at, "reason": "stop", "costs": 0.0, "pnl_net": pnl, "r_net": pnl, "risk_rs": 1.0,
            "rule_break": rule_break, "notes": ""}


class ArmourTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ws = Workspace(self.tmp).ensure()
        self.cfg = validate(deep_merge(DEFAULTS, {"capital": 2000, "broker": "dhan"}))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def frame(self, rows):
        return journal._typed(pd.DataFrame(rows))

    def test_weekly_loss_halts_until_next_monday(self):
        now = pd.Timestamp("2026-10-28 11:00", tz=IST)  # a Wednesday
        df = self.frame([jrow(1, "2026-10-26", -60.0, "2026-10-26T10:30:00+05:30"),
                         jrow(2, "2026-10-27", -45.0, "2026-10-27T10:30:00+05:30")])
        halts = armour.automatic_halts(df, self.cfg, now)
        kinds = {h["kind"]: h for h in halts}
        self.assertIn("weekly_loss", kinds)            # Rs 105 lost > 5% of 2,000
        self.assertEqual(pd.Timestamp(kinds["weekly_loss"]["until"]).date(), dt.date(2026, 11, 2))

    def test_losing_streak_and_rule_breaks(self):
        now = pd.Timestamp("2026-10-30 09:40", tz=IST)
        df = self.frame([jrow(i, d, -5.0, f"{d}T11:00:00+05:30") for i, d in
                         enumerate(["2026-10-27", "2026-10-28", "2026-10-29"], start=1)])
        kinds = {h["kind"] for h in armour.automatic_halts(df, self.cfg, now)}
        self.assertIn("losing_streak", kinds)
        df2 = self.frame([jrow(1, "2026-10-29", 3.0, "2026-10-29T11:00:00+05:30", rule_break=1),
                          jrow(2, "2026-10-29", 3.0, "2026-10-29T12:00:00+05:30", rule_break=1)])
        kinds2 = {h["kind"] for h in armour.automatic_halts(df2, self.cfg, now)}
        self.assertIn("rule_breaks", kinds2)

    def test_cooldown_after_a_loss(self):
        df = self.frame([jrow(1, "2026-10-26", -8.0, "2026-10-26T10:20:00+05:30")])
        self.assertIsNotNone(armour.cooldown_until(df, self.cfg, pd.Timestamp("2026-10-26 10:40", tz=IST)))
        self.assertIsNone(armour.cooldown_until(df, self.cfg, pd.Timestamp("2026-10-26 10:51", tz=IST)))

    def test_manual_halt_and_resume(self):
        armour.set_manual_halt(self.ws, "testing", None)
        st = armour.state(self.ws, self.cfg, self.frame([]))
        self.assertTrue(st["halted"])
        self.assertTrue(armour.clear_manual_halt(self.ws))
        self.assertFalse(armour.state(self.ws, self.cfg, self.frame([]))["halted"])


class AccountArmourTests(unittest.TestCase):
    def setUp(self):
        self.cfg = validate(deep_merge(DEFAULTS, {"capital": 2000, "broker": "dhan", "max_consecutive_losses": 5}))
        self.rules = helpers.rules(capital=2000, broker="dhan")

    def trade(self, day, sym, entry, exit_, pnl):
        return {"date": day, "symbol": sym, "setup_id": "x", "entry_minute": entry, "exit_minute": exit_,
                "pnl_net": pnl, "notional": 500.0}

    def test_cooldown_skips_entries_right_after_a_loss(self):
        d = dt.date(2026, 3, 2)
        tr = pd.DataFrame([self.trade(d, "A", 600, 610, -5.0), self.trade(d, "B", 620, 640, 4.0),
                           self.trade(d, "C", 650, 660, 4.0)])
        taken, _ = simulate_account(tr, self.rules, self.cfg)
        self.assertEqual(list(taken["symbol"]), ["A", "C"])  # B starts 10 minutes after A's losing exit

    def test_weekly_limit_stops_the_rest_of_the_week(self):
        days = [dt.date(2026, 3, 2), dt.date(2026, 3, 3), dt.date(2026, 3, 4), dt.date(2026, 3, 9)]
        tr = pd.DataFrame([self.trade(days[0], "A", 600, 610, -55.0), self.trade(days[1], "B", 600, 610, -55.0),
                           self.trade(days[2], "C", 600, 610, 10.0), self.trade(days[3], "D", 600, 610, 10.0)])
        taken, _ = simulate_account(tr, self.rules, self.cfg)
        self.assertEqual(list(taken["symbol"]), ["A", "B", "D"])  # Rs 110 lost > 5% of 2,000 halts Wednesday


class FeedLagTests(unittest.TestCase):
    def test_live_feed_reads_zero_and_stale_feed_reads_a_bar(self):
        from ndt.live import feed_lag_minutes
        now = pd.Timestamp("2026-10-26 10:07:30", tz=IST)
        self.assertEqual(feed_lag_minutes(pd.Timestamp("2026-10-26 10:05", tz=IST), now, 5), 0.0)
        self.assertEqual(feed_lag_minutes(pd.Timestamp("2026-10-26 10:00", tz=IST), now, 5), 5.0)
        self.assertEqual(feed_lag_minutes(pd.Timestamp("2026-10-26 09:15", tz=IST), now, 60), 0.0)
        self.assertEqual(feed_lag_minutes(pd.Timestamp("2026-10-23 15:25", tz=IST), now, 5), float("inf"))


class MarketRulesTests(unittest.TestCase):
    def test_nse_tick_sizes(self):
        self.assertEqual(tick_size(249.0), 0.01)
        self.assertEqual(tick_size(800.0), 0.05)
        self.assertEqual(tick_size(1500.0), 0.10)
        self.assertEqual(round_to_tick(254.873, "down"), 254.85)
        self.assertEqual(round_to_tick(254.873, "up"), 254.90)
        self.assertEqual(round_to_tick(1181.27), 1181.30)

    def test_square_off_must_beat_the_broker_cutoff(self):
        with self.assertRaises(ValueError):
            validate(deep_merge(DEFAULTS, {"broker": "groww", "square_off_time": "15:05"}))
        validate(deep_merge(DEFAULTS, {"broker": "groww", "square_off_time": "15:00"}))
        validate(deep_merge(DEFAULTS, {"broker": "zerodha", "square_off_time": "15:05"}))

    def test_results_blackout_covers_the_next_trading_day(self):
        friday = dt.date(2026, 10, 30)
        self.assertEqual(next_business_day(friday), dt.date(2026, 11, 2))
        self.assertEqual(blackout_dates([friday]), {friday, dt.date(2026, 11, 2)})


if __name__ == "__main__":
    unittest.main()
