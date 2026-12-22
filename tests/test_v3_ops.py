import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

import helpers  # noqa: F401
from ndt import autopilot, dashboard, journal, notify, planner, schedule
from ndt.config import DEFAULTS, Workspace, deep_merge, save_config, validate
from ndt.data import IST


class FakeResp:
    def __init__(self):
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b"{}"


class NotifyTests(unittest.TestCase):
    def test_ntfy_and_telegram_requests(self):
        sent = []

        def opener(req, timeout=10):
            sent.append(req)
            return FakeResp()
        cfg = validate(deep_merge(DEFAULTS, {"alerts": {"ntfy_topic": "ndt-abc", "telegram_bot_token": "123:SECRET",
                                                        "telegram_chat_id": "42"}}))
        self.assertEqual(notify.configured(cfg), ["ntfy", "telegram"])
        res = notify.send(cfg, "PASS #1 SBIN long", "BUY 2 at market", priority="high", opener=opener)
        self.assertEqual([r[1] for r in res], [True, True])
        self.assertEqual(sent[0].full_url, "https://ntfy.sh/ndt-abc")
        self.assertEqual(sent[0].data, b"BUY 2 at market")
        self.assertEqual(sent[0].get_header("Priority"), "high")
        body = json.loads(sent[1].data)
        self.assertEqual(body["chat_id"], "42")

    def test_failures_hide_the_token(self):
        def opener(req, timeout=10):
            raise OSError(f"cannot reach {req.full_url}")
        cfg = validate(deep_merge(DEFAULTS, {"alerts": {"telegram_bot_token": "123:SECRET", "telegram_chat_id": "42"}}))
        (channel, ok, err), = notify.send(cfg, "t", "m", opener=opener)
        self.assertFalse(ok)
        self.assertNotIn("SECRET", err)

    def test_topics_are_long_and_random(self):
        a, b = notify.new_topic(), notify.new_topic()
        self.assertNotEqual(a, b)
        self.assertGreaterEqual(len(a), 24)

    def test_ticket_alert_text(self):
        cand = {"id": 3, "symbol": "SBIN", "side": "short", "entry_mode": "stop", "qty": 2, "trigger": 801.5,
                "stop": 805.0, "target": None, "risk_rs": 7.0, "est_cost": 1.2, "label": "Stocks in play, short",
                "verdict": "PROMISING", "expires_at": "2026-10-27T12:00:00+05:30", "est_entry": 801.3}
        title, body = notify.ticket_alert(cand, passed=True)
        self.assertTrue(title.startswith("PASS #3 SBIN"))
        self.assertIn("STOP order SELL short 2 @ 801.50", body)
        self.assertIn("12:00", body)


class ScheduleTests(unittest.TestCase):
    def test_windows_task_and_bat(self):
        bat, text, args = schedule.windows_plan(Path("C:/Users/t/ndt_workspace"), python="C:/Py/python.exe",
                                                script=Path("C:/skills/nse-day-trader/scripts/ndt.py"))
        self.assertTrue(str(bat).endswith("ndt_autopilot.bat"))
        self.assertIn("autopilot", text)
        self.assertIn("--workspace", text)
        self.assertEqual(args[:2], ["schtasks", "/Create"])
        self.assertIn("MON,TUE,WED,THU,FRI,SAT", args)
        self.assertIn("09:05", args)

    def test_cron_line(self):
        line = schedule.cron_line(Path("/home/t/ws"), python="/usr/bin/python3", script=Path("/opt/ndt/scripts/ndt.py"))
        self.assertTrue(line.startswith("5 9 * * 1-6 "))
        self.assertIn("autopilot", line)
        self.assertIn(schedule.TASK_NAME, line)

    def test_install_replaces_old_cron_line(self):
        calls = []

        class R:
            def __init__(self, out="", rc=0):
                self.stdout, self.returncode, self.stderr = out, rc, ""

        def run(args, **kw):
            calls.append((args, kw.get("input")))
            if args == ["crontab", "-l"]:
                return R("0 1 * * * other job\n1 2 * * * old  # " + schedule.TASK_NAME + "\n")
            return R()
        if schedule.os.name == "nt":
            self.skipTest("cron path")
        schedule.install(Path("/tmp/ws"), run=run)
        new = calls[-1][1]
        self.assertIn("other job", new)
        self.assertEqual(new.count(schedule.TASK_NAME), 1)


class FakeDay(autopilot.Day):
    def __init__(self, start: str):
        self.now = pd.Timestamp(start, tz=IST)
        super().__init__(clock=lambda: self.now, sleep=self._sleep)

    def _sleep(self, seconds):
        self.now = self.now + pd.Timedelta(seconds=seconds)


class AutopilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.tmp.name).ensure()
        save_config(self.ws, {"capital": 2000, "broker": "dhan"})

    def tearDown(self):
        self.tmp.cleanup()

    def stubs(self, log, open_today=True):
        def mk(name, ret=None):
            def f(cfg):
                log.append(name)
                return ret
            return f
        return {k: mk(k) for k in ("fetch", "events", "watch", "settle", "backtest", "readiness", "dashboard")} | \
            {"open_check": mk("open_check", open_today)}

    def test_weekday_flow(self):
        day = FakeDay("2026-10-27 08:50")   # Tuesday
        log = []
        done = autopilot.run(self.ws, log=lambda m: None, day=day, actions=self.stubs(log))
        self.assertEqual(log, ["fetch", "open_check", "watch", "settle", "dashboard", "fetch", "events"])
        self.assertEqual(done[-1], "evening_fetch")
        self.assertGreaterEqual(day.minute(), autopilot.FETCH_AT)

    def test_holiday_skips_watch(self):
        log = []
        autopilot.run(self.ws, log=lambda m: None, day=FakeDay("2026-10-27 09:00"),
                      actions=self.stubs(log, open_today=False))
        self.assertNotIn("watch", log)
        self.assertIn("settle", log)

    def test_saturday_and_sunday(self):
        log = []
        autopilot.run(self.ws, log=lambda m: None, day=FakeDay("2026-10-31 09:05"), actions=self.stubs(log))
        self.assertEqual(log, ["fetch", "events", "backtest", "readiness", "dashboard"])
        log.clear()
        autopilot.run(self.ws, log=lambda m: None, day=FakeDay("2026-11-01 09:05"), actions=self.stubs(log))
        self.assertEqual(log, [])

    def test_a_failing_step_does_not_stop_the_day(self):
        log, messages = [], []
        acts = self.stubs(log)

        def broken(cfg):
            raise SystemExit("no data")
        acts["settle"] = broken
        autopilot.run(self.ws, log=messages.append, day=FakeDay("2026-10-27 16:00"), actions=acts)
        self.assertEqual(log, ["dashboard", "fetch", "events"])
        self.assertTrue(any("settle" in m and "failed" in m for m in messages))

    def test_started_late_only_does_evening_work(self):
        log = []
        autopilot.run(self.ws, log=lambda m: None, day=FakeDay("2026-10-27 16:00"), actions=self.stubs(log))
        self.assertEqual(log, ["settle", "dashboard", "fetch", "events"])


class PlannerTests(unittest.TestCase):
    def test_groww_needs_more_capital_than_dhan(self):
        g = planner.minimum_capital("groww", 0.01, 0.25)
        d = planner.minimum_capital("dhan", 0.01, 0.25)
        self.assertIsNotNone(g)
        self.assertGreater(g, 15000)
        self.assertLessEqual(d, 2000)
        for c in range(g, g + 20000, 500):          # passes from there on, not just once
            self.assertLessEqual(planner.trade_cost(c, "groww", 0.01)["cost_r"], 0.25)

    def test_affordable_count(self):
        self.assertEqual(planner.affordable({"A": 1500, "B": 2500, "C": 900}, 2000), 2)
        self.assertEqual(planner.affordable({"A": 1500, "B": 2500}, 2000, leverage=2), 2)


class PriceCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace(self.tmp.name).ensure()
        self.cfg = validate(deep_merge(DEFAULTS, {"broker": "dhan"}))

    def tearDown(self):
        self.tmp.cleanup()

    def write_rows(self, seen_minus_ref_bps: list[float], side="long"):
        rows = []
        for i, b in enumerate(seen_minus_ref_bps, start=1):
            ref = 1000.0
            sgn = 1 if side == "long" else -1
            rows.append({"id": i, "mode": "paper", "status": "closed", "date": "2026-10-20", "symbol": "SBIN",
                         "side": side, "seen_entry": ref * (1 + sgn * b / 1e4), "model_ref": ref, "suite": "5m",
                         "entry_mode": "market", "qty": 1, "pnl_net": 1.0, "r_net": 0.1})
        journal.save(self.ws, journal._typed(pd.DataFrame(rows)))

    def test_adverse_prices_suggest_more_slippage(self):
        self.write_rows([5.0] * 12)
        pc = journal.price_check(self.ws, self.cfg, pd.Timestamp("2026-10-27 18:00", tz=IST))
        self.assertEqual(pc["n"], 12)
        self.assertAlmostEqual(pc["median_bps"], 5.0, places=6)
        self.assertFalse(pc["ok"])
        self.assertEqual(pc["suggested_slippage_bps"], 5.0)

    def test_short_side_sign(self):
        self.write_rows([-1.0] * 10, side="short")   # selling 1 bp better than the open
        pc = journal.price_check(self.ws, self.cfg, pd.Timestamp("2026-10-27 18:00", tz=IST))
        self.assertAlmostEqual(pc["median_bps"], -1.0, places=6)
        self.assertTrue(pc["ok"])

    def test_readiness_needs_price_checks(self):
        r = journal.readiness(self.ws, self.cfg)
        key = [k for k in r["checks"] if k.startswith("price check")][0]
        self.assertFalse(r["checks"][key])

    def test_record_seen(self):
        self.write_rows([0.0])
        row = journal.record_seen(self.ws, 1, entry=1001.0, exit_price=1010.0)
        self.assertEqual(row["seen_entry"], 1001.0)
        self.assertEqual(row["seen_exit"], 1010.0)


class DashboardTests(unittest.TestCase):
    def test_builds_without_data_and_with_trades(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp).ensure()
            cfg = validate(deep_merge(DEFAULTS, {"broker": "dhan"}))
            page = dashboard.build(ws, cfg, pd.Timestamp("2026-10-27 16:00", tz=IST))
            self.assertIn("No gate results yet", page)
            rows = [{"id": i, "mode": "paper", "status": "closed", "date": f"2026-10-{20 + i}", "symbol": "SBIN",
                     "side": "long", "pnl_net": (-1) ** i * 5.0, "r_net": 0.1, "suite": "5m", "entry_mode": "market",
                     "qty": 1} for i in range(1, 4)]
            journal.save(ws, journal._typed(pd.DataFrame(rows)))
            path = dashboard.write(ws, cfg, pd.Timestamp("2026-10-27 16:00", tz=IST), prices={"SBIN": 800.0})
            page = Path(path).read_text(encoding="utf-8")
            self.assertIn("<svg", page)
            self.assertIn("Ready for live?", page)
            self.assertIn("Costs vs risk by account size", page)
            self.assertIn("places no orders", page)


if __name__ == "__main__":
    unittest.main()
