import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

import pandas as pd

import helpers
from ndt import data, journal
from ndt.account import simulate_account
from ndt.config import DEFAULTS, Workspace, deep_merge, validate


def trade(day, sym, entry_min, exit_min, pnl, notional=500.0):
    return {"date": day, "symbol": sym, "setup_id": "x", "entry_minute": entry_min, "exit_minute": exit_min,
            "pnl_net": pnl, "notional": notional}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.cfg = validate(deep_merge(DEFAULTS, {"capital": 2000, "broker": "dhan"}))
        self.rules = helpers.rules(capital=2000, broker="dhan")

    def test_max_trades_per_day(self):
        d = dt.date(2026, 3, 2)
        tr = pd.DataFrame([trade(d, f"S{k}", 600 + 10 * k, 605 + 10 * k, 1.0) for k in range(5)])
        taken, daily = simulate_account(tr, self.rules, self.cfg)
        self.assertEqual(len(taken), 2)

    def test_daily_loss_limit_and_streak(self):
        d = dt.date(2026, 3, 2)
        tr = pd.DataFrame([trade(d, "A", 600, 610, -45.0), trade(d, "B", 620, 630, 10.0)])
        taken, _ = simulate_account(tr, self.rules, self.cfg)
        self.assertEqual(list(taken["symbol"]), ["A"])  # Rs 45 loss > 2% of 2,000 stops the day

    def test_cash_limit_blocks_overlapping_positions(self):
        d = dt.date(2026, 3, 2)
        tr = pd.DataFrame([trade(d, "A", 600, 700, 1.0, notional=1500), trade(d, "B", 610, 650, 1.0, notional=1500),
                           trade(d, "C", 705, 710, 1.0, notional=1500)])
        taken, _ = simulate_account(tr, self.rules, self.cfg)
        self.assertEqual(list(taken["symbol"]), ["A", "C"])

    def test_daily_series_includes_quiet_days(self):
        d1, d2 = dt.date(2026, 3, 2), dt.date(2026, 3, 3)
        tr = pd.DataFrame([trade(d1, "A", 600, 610, 5.0)])
        _, daily = simulate_account(tr, self.rules, self.cfg, [d1, d2])
        self.assertEqual(list(daily.values), [5.0, 0.0])


class DataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_normalize_session_timezone_and_extremes(self):
        idx = pd.DatetimeIndex(["2026-03-02 09:10", "2026-03-02 09:15", "2026-03-02 15:30"])
        raw = pd.DataFrame({"Open": [1, 100, 1], "High": [1, 99, 1], "Low": [1, 101, 1], "Close": [1, 100.5, 1],
                            "Volume": [1, 10, 1]}, index=idx)
        out = data.normalize(raw)
        self.assertEqual(len(out), 1)  # only 09:15 is inside the session
        self.assertEqual(str(out.index.tz), "Asia/Kolkata")
        self.assertEqual(out["high"].iloc[0], 101.0)  # high and low were swapped in the raw bar
        self.assertEqual(out["low"].iloc[0], 99.0)

    def test_cache_merge_grows_history_and_new_bars_win(self):
        a = data.normalize(pd.DataFrame({"open": [1.0, 2.0], "high": [1.0, 2.0], "low": [1.0, 2.0], "close": [1.0, 2.0],
                                         "volume": [1, 1]}, index=pd.DatetimeIndex(["2026-03-02 09:15", "2026-03-02 09:20"])))
        b = data.normalize(pd.DataFrame({"open": [2.5, 3.0], "high": [2.5, 3.0], "low": [2.5, 3.0], "close": [2.5, 3.0],
                                         "volume": [1, 1]}, index=pd.DatetimeIndex(["2026-03-02 09:20", "2026-03-02 09:25"])))
        data.save_merged(self.tmp, "M&M", a)
        merged = data.save_merged(self.tmp, "M&M", b)
        back = data.load_cached(self.tmp, "M&M")
        self.assertEqual(len(back), 3)
        self.assertEqual(back["close"].tolist(), [1.0, 2.5, 3.0])
        self.assertTrue(back.index.equals(merged.index))

    def test_import_csv_with_date_and_time_columns(self):
        path = self.tmp / "x.csv"
        path.write_text("Date,Time,Open,High,Low,Close,Volume\n2026-03-02,09:15,10,11,9,10.5,100\n", encoding="utf-8")
        out = data.import_csv(path)
        self.assertEqual(out.index[0].hour * 60 + out.index[0].minute, 555)
        self.assertEqual(out["close"].iloc[0], 10.5)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ws = Workspace(self.tmp).ensure()
        self.cfg = validate(deep_merge(DEFAULTS, {"capital": 2000, "broker": "dhan"}))
        self.rules = helpers.rules(capital=2000, broker="dhan")
        self.now = pd.Timestamp("2026-03-02 10:01", tz="Asia/Kolkata")
        self.cand = {"id": 1, "symbol": "ITC", "fs": "orb_long", "setup_id": "orb_long[x]", "verdict": "PROMISING",
                     "side": "long", "signal_minute": 595, "est_entry": 400.0, "stop": 396.0, "target": 406.0,
                     "qty": 5, "notional": 2000.0, "cost_r": 0.1, "risk_rs": 20.0, "est_cost": 2.0,
                     "expires_at": "2026-03-02T10:05:00+05:30", "label": "x", "signal_time": "09:55",
                     "square_off": "15:00", "target_profit_rs": 28.0, "market_move": 0.003,
                     "data_lag_min": 0.5, "results_day": False, "target_r": 1.5}

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_take_close_and_limits(self):
        state = journal.day_state(journal.load(self.ws), "2026-03-02")
        checks = journal.risk_checks(self.cfg, self.rules, self.cand, state, self.now, False)
        self.assertTrue(all(ok for _, ok, _ in checks), checks)
        journal.take(self.ws, self.cfg, self.cand, checks, fill=None, force=False, now=self.now)
        row = journal.close(self.ws, self.cfg, self.rules, 1, 396.0, "stop", self.now)
        self.assertLess(row["pnl_net"], -20.0)  # full stop plus costs
        state = journal.day_state(journal.load(self.ws), "2026-03-02")
        self.assertEqual(state["trades"], 1)
        self.assertEqual(state["consecutive_losses"], 1)

    def test_blocked_ticket_is_not_recorded(self):
        late = pd.Timestamp("2026-03-02 10:20", tz="Asia/Kolkata")
        state = journal.day_state(journal.load(self.ws), "2026-03-02")
        checks = journal.risk_checks(self.cfg, self.rules, self.cand, state, late, False)
        self.assertFalse(all(ok for _, ok, _ in checks))
        with self.assertRaises(SystemExit):
            journal.take(self.ws, self.cfg, self.cand, checks, fill=None, force=False, now=late)
        self.assertEqual(len(journal.load(self.ws)), 0)

    def test_live_mode_needs_readiness(self):
        cfg = dict(self.cfg, mode="live")
        state = journal.day_state(journal.load(self.ws), "2026-03-02")
        checks = dict((n, ok) for n, ok, _ in journal.risk_checks(cfg, self.rules, self.cand, state, self.now, False))
        self.assertFalse(checks["live readiness"])
        self.assertFalse(checks["setup allowed"])  # PROMISING setups never get live tickets


if __name__ == "__main__":
    unittest.main()
