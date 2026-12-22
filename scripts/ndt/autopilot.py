"""Autopilot: one command that runs the whole trading day for you, without placing any order.

Monday to Friday (IST):
  09:05  bring the price history up to date (yesterday's bars)
  09:20  check the market is open today (no bars by 09:40 = holiday: skip to the evening)
  09:20-14:30  scan after every bar; new tickets go to your screen and, if set up, your phone
  15:40  settle paper trades, forward-test the day (drift kill switch), phone summary, dashboard
  15:45  fetch today's bars (and the results calendar when it is stale)
Saturday: fetch, re-run the backtest and readiness, refresh the dashboard, phone summary.
Sunday: nothing.

You still read every ticket and place every order yourself.
"""
from __future__ import annotations

import time

import pandas as pd

from . import armour, dataset, events, forward, journal, live, notify
from .config import Workspace, hhmm_to_min, load_config
from .data import IST

MORNING = 9 * 60 + 5
OPEN_CHECK_UNTIL = 9 * 60 + 40
SETTLE_AT = 15 * 60 + 40
FETCH_AT = 15 * 60 + 45


class Day:
    """Clock helpers that tests can drive."""

    def __init__(self, clock=None, sleep=time.sleep):
        self.clock = clock or (lambda: pd.Timestamp.now(tz=IST))
        self.sleep = sleep

    def minute(self) -> int:
        now = self.clock()
        return now.hour * 60 + now.minute

    def wait_until(self, minute: int) -> None:
        while self.minute() < minute:
            self.sleep(min(60.0, max(1.0, (minute - self.minute()) * 60.0)))


def market_open_today(ws: Workspace, cfg: dict, day: Day, log) -> bool:
    """True once today's NIFTY 50 bars appear; False if none by 09:40 (a holiday)."""
    day.wait_until(9 * 60 + 20)
    while True:
        now = day.clock()
        frame = dataset.index_frame_today(ws, cfg, now, log=lambda m: None)
        if frame is not None and (pd.Series(frame.index.date) == now.date()).any():
            return True
        if day.minute() >= OPEN_CHECK_UNTIL:
            return False
        day.sleep(60.0)


def summary_text(ws: Workspace, cfg: dict, now: pd.Timestamp) -> str:
    df = journal.load(ws)
    today = df[(df["date"] == str(now.date())) & (df["status"] == "closed")]
    st = armour.state(ws, cfg, df, now)
    closed = df[(df["status"] == "closed") & (df["mode"] == cfg["mode"])]
    parts = [f"Today: {len(today)} closed trade(s), Rs {today['pnl_net'].sum():+.2f} after costs."]
    if len(closed):
        parts.append(f"All {cfg['mode']} trades: {len(closed)}, Rs {closed['pnl_net'].sum():+.2f}.")
    parts += armour.describe(st)
    return " ".join(parts)


def run(ws: Workspace, log=print, day: Day | None = None, actions: dict | None = None) -> list[str]:
    """Run today's schedule. Returns the list of steps done (for tests and the log)."""
    day = day or Day()
    acts = {
        "fetch": lambda cfg: dataset.fetch_history(ws, cfg, log=log),
        "events": lambda cfg: events.refresh(ws, dataset.backtest_universe(ws, cfg, log=lambda m: None)[0], log=log),
        "watch": lambda cfg: live.watch(ws, cfg, on_new=lambda c: log(
            f"  NEW #{c['id']} {c['symbol']} {c['side']} {c['label']} -> python scripts/ndt.py ticket {c['id']}"),
            log=log, clock=day.clock, sleep=day.sleep),
        "settle": lambda cfg: journal.settle_paper(ws, cfg, None, day.clock(), log=log),
        "forward": lambda cfg: forward_step(ws, cfg, day.clock(), log),
        "backtest": lambda cfg: _backtest(ws),
        "readiness": lambda cfg: journal.readiness(ws, cfg),
        "dashboard": lambda cfg: _dashboard(ws, cfg, day.clock()),
        "open_check": lambda cfg: market_open_today(ws, cfg, day, log),
    }
    acts.update(actions or {})

    def safe(name, fn):
        def call(cfg):
            try:
                return fn(cfg)
            except KeyboardInterrupt:
                raise
            except BaseException as exc:   # keep the day going: one failed step must not stop the rest
                log(f"  step '{name}' failed: {exc}")
                return None
        return call
    acts = {k: safe(k, f) for k, f in acts.items()}
    done: list[str] = []
    cfg = load_config(ws)
    now = day.clock()
    wd = now.weekday()
    channels = notify.configured(cfg)
    if wd == 6:
        log("Sunday: nothing to do.")
        return done
    if wd == 5:
        log("Saturday: weekly refresh.")
        for step in ("fetch", "events", "backtest", "readiness", "dashboard"):
            acts[step](cfg)
            done.append(step)
        text = weekly_text(ws)
        log(text)
        if channels and cfg.get("alerts", {}).get("daily_summary", True):
            notify.send(cfg, "Weekly re-test done", text)
        return done
    if day.minute() < SETTLE_AT:
        day.wait_until(MORNING)
        log("Morning: updating price history.")
        acts["fetch"](cfg)
        done.append("fetch")
        cfg = load_config(ws)   # pick up any change you made overnight
        if acts["open_check"](cfg):
            done.append("open")
            last_entry = max(hhmm_to_min(cfg["last_entry_time"]), hhmm_to_min(cfg["hourly"]["last_entry_time"]))
            if day.minute() <= last_entry:
                acts["watch"](cfg)
                done.append("watch")
        else:
            log("No bars from the exchange by 09:40: the market looks closed today (holiday).")
            done.append("holiday")
    day.wait_until(SETTLE_AT)
    if cfg["mode"] == "paper":
        acts["settle"](cfg)
        done.append("settle")
    acts["forward"](cfg)
    done.append("forward")
    acts["dashboard"](cfg)
    done.append("dashboard")
    if channels and cfg.get("alerts", {}).get("daily_summary", True):
        notify.send(cfg, "End of day", summary_text(ws, cfg, day.clock()))
        done.append("summary")
    day.wait_until(FETCH_AT)
    acts["fetch"](cfg)
    acts["events"](cfg)
    done.append("evening_fetch")
    log("Autopilot finished for today.")
    return done


def weekly_text(ws: Workspace) -> str:
    """One line for the Saturday alert: which setups may get tickets after the re-test."""
    names, tested = [], False
    for suite in ("5m", "1h"):
        gate = forward.load_gate(ws, suite)
        if gate:
            tested = True
            for fs, (verdict, _pick, _rule) in forward.eligible(gate).items():
                names.append(f"{gate['results'][fs].get('label', fs)} ({verdict})")
    if not tested:
        return "No gate results yet: the backtest did not run."
    if not names:
        return "Weekly re-test done: nothing qualifies, so there will be no tickets next week."
    return "Weekly re-test done. May get tickets next week: " + ", ".join(names) + ". Paper trade first."


def forward_step(ws: Workspace, cfg: dict, now: pd.Timestamp, log=print) -> dict:
    """Forward-test every finished session not yet tested with the current gate, run the drift
    check, and alert on suspensions and lifts."""
    for d in forward.pending_days(ws, now, skip_done=True):
        forward.run_day(ws, cfg, d, now=now, log=log)
    res = forward.drift(ws, cfg, now)
    for line in forward.describe(res):
        log(line)
    channels = notify.configured(cfg)
    for key, old, new in res["changes"]:
        s = res["setups"][key]
        if new == "suspended":
            msg = (f"{s['label']} suspended: forward {s['forward_mean_r']:+.2f}R a trade over {s['forward_trades']} "
                   f"trades vs {s['backtest_mean_r']:+.2f}R in the backtest. Its tickets will show BLOCK.")
        elif old == "suspended":
            msg = f"{s['label']} is back within the backtest's range; the suspension is lifted."
        else:
            continue
        log(msg)
        if channels and cfg.get("alerts", {}).get("on_halt", True):
            notify.send(cfg, "Drift kill switch", msg, priority="high", tags="warning")
    return res


def _backtest(ws: Workspace) -> None:
    from .cli import main
    main(["--workspace", str(ws.root), "backtest"])


def _dashboard(ws: Workspace, cfg: dict, now: pd.Timestamp) -> None:
    from . import dashboard
    dashboard.write(ws, cfg, now)
