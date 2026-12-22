"""Live scan: look for signals on the latest completed bar of today's session, with the armour on."""
from __future__ import annotations

import json
import math
import time

import numpy as np
import pandas as pd

from . import armour, dataset, events, forward, journal, notify, priority, universe
from .bars import DayBars
from .config import Workspace, hhmm_to_min
from .costs import round_to_tick, round_trip
from .data import IST, OPEN_MIN
from .engine import Rules, size_position
from .report import LABEL
from .setups import SIP_LAST_TRIGGER, SUITES, Setup, Signal, setup_from_id, signals_for_day, suite_of
from .validate import PROMISING, TRADABLE

feed_lag_minutes = dataset.feed_lag_minutes   # kept here for older imports


def sip_first_entry(cfg: dict) -> int:
    """Stocks-in-play stop orders go in once the opening candle is complete (09:20 or 09:25)."""
    return OPEN_MIN + dataset.open_minutes(cfg)


def load_gate(ws: Workspace, suite: str = "5m") -> dict | None:
    path = ws.gate_path_for(suite)
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def allowed_setups(gate: dict | None, cfg: dict) -> dict[str, tuple[str, str, str]]:
    """{family_side: (verdict, parameter pick, priority rule)} for setups that may get tickets."""
    out = {}
    if not gate:
        return out
    for fs, r in gate["results"].items():
        v = r["verdict"]
        ok = v == TRADABLE or (cfg["mode"] == "paper" and cfg.get("allow_promising_in_paper") and v == PROMISING)
        if ok and r.get("current_pick"):
            out[fs] = (v, r["current_pick"], r.get("current_rule") or "first")
    return out


def _round_levels(side: str, stop: float, target: float | None) -> tuple[float, float | None]:
    """Stops move away from the entry (a little more risk, never less); targets go to the nearest tick."""
    stop_r = round_to_tick(stop, "down" if side == "long" else "up")
    target_r = round_to_tick(target, "nearest") if target is not None else None
    return stop_r, target_r


def build_candidate(day: DayBars, setup: Setup, sig: Signal, rules: Rules, verdict: str,
                    lag_min: float, now: pd.Timestamp, sip_first: int = OPEN_MIN + 10) -> tuple[dict | None, str]:
    sgn = 1 if sig.side == "long" else -1
    suite = suite_of(setup.family)
    signal_min = int(day.minute[sig.sig_idx])
    if sig.entry_mode == "stop":
        # Already triggered in a completed bar? Then the order would have filled earlier: skip.
        later = np.arange(sig.sig_idx + 1, day.n)
        hit = (day.h[later] >= sig.entry_level) if sig.side == "long" else (day.l[later] <= sig.entry_level)
        if later.size and hit.any():
            return None, "stop level already crossed"
        trigger = round_to_tick(sig.entry_level, "up" if sig.side == "long" else "down")
        est_entry = trigger * (1 + sgn * rules.slip)
        stop_dist = float(sig.stop_dist)
        raw_stop = est_entry - sgn * stop_dist
        window = (sip_first, SIP_LAST_TRIGGER)
        expires = day.ts(SIP_LAST_TRIGGER)
    else:
        trigger = None
        est_entry = float(day.c[sig.sig_idx]) * (1 + sgn * rules.slip)
        stop_dist = None
        raw_stop = sig.stop
        window = (rules.first_entry_min, rules.last_entry_min)
        expires = day.ts(signal_min + day.bar_min + min(day.bar_min, 10))
    stop, _ = _round_levels(sig.side, raw_stop, None)
    risk_ps = (est_entry - stop) * sgn
    if risk_ps <= 0:
        return None, "price already beyond the stop"
    if risk_ps < est_entry * rules.min_stop_frac:
        return None, "stop too tight"
    qty, why = size_position(est_entry, risk_ps, rules)
    if qty < 1:
        return None, why.replace("_", " ")
    est_cost = round_trip(est_entry, est_entry, qty, sig.side, rules.fees)["total"]
    risk_rs = qty * risk_ps
    target = est_entry + sgn * sig.target_r * risk_ps if sig.target_r > 0 else None
    _, target = _round_levels(sig.side, stop, target)
    target_profit = None
    if target is not None:
        target_profit = sgn * (target - est_entry) * qty - round_trip(est_entry, target, qty, sig.side, rules.fees)["total"]
    square = f"{rules.square_off_min // 60:02d}:{rules.square_off_min % 60:02d}"
    return {
        "symbol": day.symbol, "suite": suite, "bar_min": day.bar_min, "fs": setup.fs,
        "label": LABEL.get(setup.fs, setup.fs), "setup_id": setup.id, "verdict": verdict, "side": sig.side,
        "entry_mode": "stop" if sig.entry_mode == "stop" else "market",
        "trigger": trigger, "stop_dist": stop_dist, "valid_until_minute": SIP_LAST_TRIGGER if trigger else None,
        "rvol": float(day.rvol) if np.isfinite(day.rvol) else None, "rv_rank": int(day.rv_rank),
        "signal_minute": signal_min, "signal_time": f"{signal_min // 60:02d}:{signal_min % 60:02d}",
        "ref_price": float(day.c[-1]), "est_entry": est_entry, "stop": float(stop), "target": target,
        "target_r": sig.target_r, "qty": int(qty), "risk_ps": risk_ps, "risk_rs": risk_rs,
        "notional": qty * est_entry, "est_cost": est_cost, "cost_r": est_cost / risk_rs,
        "target_profit_rs": target_profit, "square_off": square,
        "broker_cutoff": rules.fees.auto_square_off, "broker_cutoff_charge": rules.fees.auto_square_off_charge,
        "window_start_min": window[0], "window_end_min": window[1],
        "data_lag_min": round(lag_min, 1), "generated_at": now.isoformat(timespec="seconds"),
        "expires_at": expires.isoformat(),
    }, ""


def scan(ws: Workspace, cfg: dict, now: pd.Timestamp | None = None, log=print) -> list[dict]:
    now = now or pd.Timestamp.now(tz=IST)
    gates = {suite: load_gate(ws, suite) for suite in SUITES}
    if not any(gates.values()):
        raise SystemExit("No gate results yet. Run `fetch` and then `backtest` first.")
    jdf = journal.load(ws)
    st = armour.state(ws, cfg, jdf, now)
    if st["halted"]:
        for line in armour.describe(st):
            log(line)
        log("No scan while halted.")
        _write(ws, [], now)
        return []
    allowed = {suite: allowed_setups(gates[suite], cfg) for suite in SUITES}
    if not any(allowed.values()):
        log("No setup is allowed to trade. That is the gate protecting your money, not a bug.")
        for suite, gate in gates.items():
            if gate:
                log(f"  {suite}: " + ", ".join(f"{fs}={r['verdict']}" for fs, r in gate["results"].items()))
        _write(ws, [], now)
        return []
    if now.weekday() >= 5:
        log("Market is closed today (weekend).")
        _write(ws, [], now)
        return []
    minute = now.hour * 60 + now.minute
    sip_first = sip_first_entry(cfg)
    rules5, rules1h = Rules.from_config(cfg, "5m"), Rules.from_config(cfg, "1h")
    open_from = min(sip_first if any(fs.startswith("stocks_in_play") for fs in allowed["5m"]) else rules5.first_entry_min,
                    rules1h.first_entry_min if allowed["1h"] else 24 * 60)
    open_to = max(rules5.last_entry_min if allowed["5m"] else 0, rules1h.last_entry_min if allowed["1h"] else 0)
    if minute < open_from - 5 or minute > open_to + 5:
        log(f"Outside the entry window ({open_from // 60:02d}:{open_from % 60:02d}-{open_to // 60:02d}:{open_to % 60:02d} IST). Nothing to scan.")
        _write(ws, [], now)
        return []
    symbols = universe.resolve(cfg, ws, log=log)
    blackout = events.load_blackout(ws)
    if not blackout and cfg.get("armour", {}).get("skip_results_days"):
        log("  results calendar missing: run `fetch` to download it. Results-day checks will block tickets.")
    top = int(cfg.get("priority", {}).get("in_play_top", 10))
    halted_setups = forward.suspended(ws)
    for key, why in halted_setups.items():
        log(f"  drift kill switch: {key} suspended ({why}).")
    index_frame = dataset.index_frame_today(ws, cfg, now, log)
    move = armour.market_move(index_frame, now)
    from_open = armour.market_from_open(index_frame, now)
    cands, skipped, lags = [], {}, []
    for suite, picks in allowed.items():
        if not picks:
            continue
        rules = rules5 if suite == "5m" else rules1h
        setups = {setup_from_id(pick): (verdict, rule) for verdict, pick, rule in picks.values()}
        today, suite_lags, used = dataset.today_days(ws, cfg, symbols, suite, now, log)
        lag = float(np.median(suite_lags)) if suite_lags else float("nan")
        lags += suite_lags
        for sym, day in today.items():
            sigs = signals_for_day(day, list(setups), rules.first_entry_min, rules.last_entry_min, live=True)
            for setup, sig in sigs.items():
                if sig.entry_mode != "stop" and sig.sig_idx != day.n - 1:
                    continue  # an older signal: its entry bar has passed
                if sig.entry_mode == "stop" and not (sip_first <= minute <= SIP_LAST_TRIGGER):
                    continue
                verdict, rule = setups[setup]
                cand, why = build_candidate(day, setup, sig, rules, verdict, lag, now, sip_first)
                if cand is None:
                    skipped[why] = skipped.get(why, 0) + 1
                    continue
                cand["data_lag_min"] = round(lag, 1) if np.isfinite(lag) else None
                cand["data_source"] = used
                cand["market_move"] = move
                cand["market_from_open"] = from_open
                cand["results_day"] = bool(now.date() in blackout.get(sym, set())) if blackout else \
                    bool(cfg.get("armour", {}).get("skip_results_days"))
                if cand["cost_r"] > rules.max_cost_to_risk:
                    skipped["costs too high"] = skipped.get("costs too high", 0) + 1
                    continue
                why = halted_setups.get(f"{suite}:{setup.fs}")
                cand["drift"] = "suspended" if why else "ok"
                cand["drift_note"] = why or ""
                ok, note = priority.candidate_allowed(cand, rule, top)
                cand["priority_rule"], cand["priority_note"] = rule, note
                if not ok:
                    skipped["outside the priority rule"] = skipped.get("outside the priority rule", 0) + 1
                    continue
                cands.append(cand)
    if lags and float(np.median(lags)) > float(cfg.get("armour", {}).get("max_data_lag_min", 3.0)):
        log(f"WARNING: price data is about {np.median(lags):.0f} minutes behind. Tickets will be blocked.")
    if move is not None:
        log(f"  NIFTY 50: {move * 100:+.2f}% from yesterday's close" +
            (f", {from_open * 100:+.2f}% since the open." if from_open is not None else "."))
    for line in armour.describe(st):
        log(line)
    cands.sort(key=lambda c: (c["entry_mode"] != "market", c.get("rv_rank") or 10_000, c["cost_r"], c["symbol"]))
    for k, c in enumerate(cands, start=1):
        c["id"] = k
    if skipped:
        log("  signals skipped: " + ", ".join(f"{k} ({v})" for k, v in skipped.items()))
    _write(ws, cands, now)
    return cands


def _write(ws: Workspace, cands: list[dict], now: pd.Timestamp) -> None:
    ws.ensure()

    def clean(v):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        if isinstance(v, (np.floating,)):
            return float(v)
        if isinstance(v, (np.integer,)):
            return int(v)
        return v
    with open(ws.candidates_path, "w", encoding="utf-8") as fh:
        json.dump({"scanned_at": now.isoformat(timespec="seconds"),
                   "candidates": [{k: clean(v) for k, v in c.items()} for c in cands]}, fh, indent=1)


def load_candidates(ws: Workspace) -> list[dict]:
    if not ws.candidates_path.exists():
        raise SystemExit("No scan results. Run `scan` first.")
    with open(ws.candidates_path, encoding="utf-8") as fh:
        return json.load(fh)["candidates"]


def check_candidate(ws: Workspace, cfg: dict, cand: dict, now: pd.Timestamp) -> list:
    rules = Rules.from_config(cfg, cand.get("suite", "5m"))
    jdf = journal.load(ws)
    state = journal.day_state(jdf, str(now.date()))
    st = armour.state(ws, cfg, jdf, now)
    return journal.risk_checks(cfg, rules, cand, state, now, journal.readiness_ok(ws), st)


def watch(ws: Workspace, cfg: dict, on_new, log=print, clock=None, sleep=time.sleep, stop_at: int | None = None) -> None:
    """Re-scan just after every 5-minute bar closes until the entry window ends. New candidates go
    to `on_new` and, if alerts are set up, to your phone."""
    clock = clock or (lambda: pd.Timestamp.now(tz=IST))
    last_entry = stop_at or max(hhmm_to_min(cfg["last_entry_time"]), hhmm_to_min(cfg["hourly"]["last_entry_time"]))
    seen: set = set()
    halt_sent = False
    channels = notify.configured(cfg)
    log("Watching. Press Ctrl+C to stop." + (f" Alerts go to: {', '.join(channels)}." if channels else ""))
    try:
        while True:
            now = clock()
            minute = now.hour * 60 + now.minute
            if now.weekday() >= 5 or minute > last_entry:
                log("Entry window is over for today.")
                return
            nxt = now.floor("5min") + pd.Timedelta(minutes=5, seconds=25)
            while clock() < nxt:
                sleep(min(5.0, max(0.5, (nxt - clock()).total_seconds())))
            now = clock()
            for cand in scan(ws, cfg, now=now, log=log):
                key = (cand["symbol"], cand["setup_id"], cand["signal_minute"])
                if key in seen:
                    continue
                seen.add(key)
                on_new(cand)
                if channels and cfg.get("alerts", {}).get("on_signal", True):
                    checks = check_candidate(ws, cfg, cand, now)
                    title, body = notify.ticket_alert(cand, all(ok for _, ok, _ in checks))
                    for channel, ok, err in notify.send(cfg, title, body, priority="high", tags="chart_with_upwards_trend"):
                        if not ok:
                            log(f"  alert via {channel} failed: {err}")
            try:
                from . import dashboard
                dashboard.write(ws, cfg, now)
            except Exception as exc:   # the dashboard is a convenience; scanning goes on
                log(f"  dashboard not updated: {exc}")
            st = armour.state(ws, cfg, journal.load(ws), now)
            if st["halted"] and not halt_sent and channels and cfg.get("alerts", {}).get("on_halt", True):
                notify.send(cfg, "Trading halted", " ".join(armour.describe(st)), priority="high", tags="no_entry")
                halt_sent = True
    except KeyboardInterrupt:
        log("Stopped.")
