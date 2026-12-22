import datetime as dt
import json
import os
import tempfile
import unittest

import numpy as np
import pandas as pd

import helpers  # noqa: F401
from synth import business_days, make_symbol
from ndt import autopilot, data, forward, journal
from ndt.config import Workspace, load_config, save_config
from ndt.setups import build_grid

IST = "Asia/Kolkata"


def write_gate(ws: Workspace, results: dict, last_day: str, generated: str = "2026-03-01 10:00 IST") -> None:
    with open(ws.gate_path, "w", encoding="utf-8") as fh:
        json.dump({"generated_at": generated, "meta": {"last_day": last_day, "suite": "5m"}, "results": results}, fh)


def backtest_oos(mean_r: float, days: int = 100, per_day: int = 2, seed: int = 1) -> list:
    rng = np.random.default_rng(seed)
    start = dt.date(2025, 1, 1)
    out = []
    for k in range(days):
        for r in rng.normal(mean_r, 0.8, per_day):
            out.append([str(start + dt.timedelta(days=k)), float(r)])
    return out


def write_forward(ws: Workspace, rs: list[float], n_days: int, fs: str = "orb_short") -> None:
    days = business_days(n_days, dt.date(2026, 4, 1))
    rows = [{"date": str(days[k % n_days]), "suite": "5m", "fs": fs, "setup_id": "x", "rule": "first", "symbol": "A",
             "side": "short", "signal_minute": 600, "entry_minute": 605, "exit_minute": 900, "entry": 100, "stop": 101,
             "target": np.nan, "exit": 100, "qty": 1, "risk_rs": 20.0, "costs": 1.0, "pnl_net": r * 20, "r_net": r,
             "reason": "stop", "taken": k % 3 == 0, "gate_generated_at": "g", "gate_last_day": "2026-03-31"}
            for k, r in enumerate(rs)]
    pd.DataFrame(rows, columns=forward.COLUMNS).to_csv(ws.forward_path, index=False)


class DriftTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.tmp.name).ensure()
        save_config(self.ws, {"broker": "dhan"})
        self.cfg = load_config(self.ws)
        write_gate(self.ws, {"orb_short": {"verdict": "PROMISING", "current_pick": "x", "label": "ORB short",
                                           "oos_r": backtest_oos(0.3)}}, "2026-03-31")

    def tearDown(self):
        self.tmp.cleanup()

    def test_far_worse_forward_results_suspend_the_setup(self):
        write_forward(self.ws, [-0.9] * 30, 12)
        d = forward.drift(self.ws, self.cfg)
        s = d["setups"]["5m:orb_short"]
        self.assertEqual(s["status"], "suspended")
        self.assertLess(s["p_value"], 0.05)
        self.assertIn("5m:orb_short", forward.suspended(self.ws))
        self.assertEqual(d["changes"], [("5m:orb_short", None, "suspended")])

    def test_normal_forward_results_are_ok_and_lift_a_suspension(self):
        write_forward(self.ws, [-0.9] * 30, 12)
        forward.drift(self.ws, self.cfg)
        write_forward(self.ws, list(np.random.default_rng(3).normal(0.3, 0.8, 40)), 15)
        d = forward.drift(self.ws, self.cfg)
        self.assertEqual(d["setups"]["5m:orb_short"]["status"], "ok")
        self.assertEqual(d["changes"], [("5m:orb_short", "suspended", "ok")])
        self.assertEqual(forward.suspended(self.ws), {})

    def test_too_few_trades_only_collect(self):
        write_forward(self.ws, [-2.0] * 8, 4)
        self.assertEqual(forward.drift(self.ws, self.cfg)["setups"]["5m:orb_short"]["status"], "collecting")

    def test_no_forward_trades_waits(self):
        self.assertEqual(forward.drift(self.ws, self.cfg)["setups"]["5m:orb_short"]["status"], "waiting")

    def test_weekly_alert_names_what_qualifies(self):
        self.assertIn("ORB short (PROMISING)", autopilot.weekly_text(self.ws))
        write_gate(self.ws, {"orb_short": {"verdict": "REJECTED", "current_pick": None}}, "2026-03-31")
        self.assertIn("nothing qualifies", autopilot.weekly_text(self.ws))

    def test_suspended_setup_blocks_its_tickets(self):
        cfg = self.cfg
        rules = helpers.rules(broker="dhan")
        now = pd.Timestamp("2026-04-20 10:02", tz=IST)
        cand = {"verdict": "PROMISING", "expires_at": "2026-04-20T10:05:00+05:30", "window_start_min": 570,
                "window_end_min": 870, "market_move": 0.001, "data_lag_min": 0.5, "results_day": False,
                "symbol": "SBIN", "notional": 800.0, "cost_r": 0.1, "drift": "suspended",
                "drift_note": "forward results far below the backtest"}
        state = {"trades": 0, "realized": 0.0, "consecutive_losses": 0, "open_symbols": set(), "open_notional": 0.0}
        checks = {name: ok for name, ok, _ in journal.risk_checks(cfg, rules, cand, state, now, False, {})}
        self.assertFalse(checks["not suspended by drift"])
        cand["drift"] = "ok"
        checks = {name: ok for name, ok, _ in journal.risk_checks(cfg, rules, cand, state, now, False, {})}
        self.assertTrue(checks["not suspended by drift"])


class ForwardRunTests(unittest.TestCase):
    """End to end on synthetic bars: the locked-in pick runs on a day after the backtest's data."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ws = Workspace(cls.tmp.name).ensure()
        cls.days = business_days(40)
        cls.symbols = [f"S{i:02d}" for i in range(12)]
        save_config(cls.ws, {"broker": "dhan", "capital": 20000, "universe": cls.symbols, "max_cost_to_risk": 1.0,
                             "armour": {"skip_results_days": False}})
        folder = cls.ws.data_dir_for("5m", "upstox")
        for i, sym in enumerate(cls.symbols):
            data.save_merged(folder, sym, make_symbol(900 + i, cls.days, price=200 + 20 * i, orb_drift=0.0012),
                             compressed=True)
        cls.ws.upstox_master_path.write_text("{}", encoding="utf-8")     # no network in tests
        cls.pick = next(s for s in build_grid(suite="5m") if s.fs == "orb_long" and s.get("target_r") == 0.0
                        and s.get("stop") == "far" and s.get("or_minutes") == 30)
        write_gate(cls.ws, {"orb_long": {"verdict": "PROMISING", "current_pick": cls.pick.id, "current_rule": "first",
                                         "label": "ORB long", "oos_r": backtest_oos(0.2)}}, str(cls.days[-3]))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_runs_the_pick_on_a_new_day_and_replaces_on_rerun(self):
        cfg = load_config(self.ws)
        day = self.days[-1]
        now = pd.Timestamp(dt.datetime.combine(day, dt.time(16, 0)), tz=IST)
        rows = forward.run_day(self.ws, cfg, day, now=now, log=lambda m: None)
        self.assertGreater(len(rows), 0)
        self.assertTrue((rows["date"] == str(day)).all())
        self.assertTrue((rows["setup_id"] == self.pick.id).all())
        self.assertLessEqual(int(rows["taken"].sum()), int(cfg["max_trades_per_day"]))
        forward.run_day(self.ws, cfg, day, now=now, log=lambda m: None)
        logged = forward.load(self.ws)
        self.assertEqual(int((logged["date"] == str(day)).sum()), len(rows))

    def test_days_inside_the_backtest_are_never_forward_days(self):
        cfg = load_config(self.ws)
        day = self.days[-3]
        now = pd.Timestamp(dt.datetime.combine(self.days[-1], dt.time(16, 0)), tz=IST)
        msgs = []
        rows = forward.run_day(self.ws, cfg, day, now=now, log=msgs.append)
        self.assertTrue(rows.empty)
        self.assertTrue(any("inside the backtest" in m for m in msgs))

    def test_unfinished_session_is_not_tested(self):
        cfg = load_config(self.ws)
        day = self.days[-1]
        now = pd.Timestamp(dt.datetime.combine(day, dt.time(14, 0)), tz=IST)
        self.assertTrue(forward.run_day(self.ws, cfg, day, now=now, log=lambda m: None).empty)

    def test_pending_days_skip_sessions_already_done(self):
        now = pd.Timestamp(dt.datetime.combine(self.days[-1], dt.time(16, 0)), tz=IST)
        self.assertEqual(forward.pending_days(self.ws, now), [self.days[-2], self.days[-1]])
        cfg = load_config(self.ws)
        forward.run_day(self.ws, cfg, self.days[-2], now=now, log=lambda m: None)
        self.assertNotIn(self.days[-2], forward.pending_days(self.ws, now, skip_done=True))

    def test_autopilot_step_runs_forward_and_drift(self):
        cfg = load_config(self.ws)
        now = pd.Timestamp(dt.datetime.combine(self.days[-1], dt.time(15, 40)), tz=IST)
        res = autopilot.forward_step(self.ws, cfg, now, log=lambda m: None)
        self.assertIn("5m:orb_long", res["setups"])
        self.assertTrue(os.path.exists(self.ws.drift_path))


if __name__ == "__main__":
    unittest.main()
