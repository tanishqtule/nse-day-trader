"""Forward test and drift kill switch.

A backtest, however careful, judges the past. The forward test judges each new day as it comes.
After the session, the setups that may get tickets (TRADABLE or PROMISING) are run on that day's
bars with the parameters and signal rule locked in gate.json before the day started. Nothing is
re-fitted. Every signal goes into forward.csv with what would have happened and whether your
account (trades per day, loss limits, cash) would have taken it. Days already inside the
backtest's data are never forward-tested.

Drift kill switch: once a setup has at least 20 forward trades over 10 days, its forward average
is compared with its backtest's unseen-data results. If results this bad would happen less than
5% of the time when drawing the same number of days from the backtest, the setup is suspended:
its tickets show BLOCK and an alert goes out. The forward test keeps running on suspended setups,
so the suspension lifts on its own once later results bring them back into the normal range.
"""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

from . import data, dataset, events, membership, priority, universe, upstox
from .account import simulate_account
from .bars import MIN_BARS_PER_DAY, rank_relative_volume, resample_hourly, split_days
from .config import Workspace
from .data import INDEX_SYMBOL, IST
from .engine import Filters, Rules, backtest
from .setups import SUITES, setup_from_id
from .validate import PROMISING, TRADABLE

COLUMNS = ["date", "suite", "fs", "setup_id", "rule", "symbol", "side", "signal_minute", "entry_minute",
           "exit_minute", "entry", "stop", "target", "exit", "qty", "risk_rs", "costs", "pnl_net", "r_net",
           "reason", "taken", "gate_generated_at", "gate_last_day"]
HISTORY_DAYS = 45       # calendar days of history loaded before the forward day (14-day look-backs)
SESSION_DONE = 15 * 60 + 35


# ---- the log ---------------------------------------------------------------------------------------

def load(ws: Workspace) -> pd.DataFrame:
    if not ws.forward_path.exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(ws.forward_path, dtype={"date": str, "suite": str, "fs": str, "setup_id": str})
    for col in COLUMNS:
        if col not in df:
            df[col] = np.nan
    df["taken"] = df["taken"].astype(str).str.lower().isin(("true", "1"))
    return df[COLUMNS]


def _save(ws: Workspace, df: pd.DataFrame) -> None:
    ws.ensure()
    df.sort_values(["date", "suite", "entry_minute", "symbol", "fs"]).to_csv(ws.forward_path, index=False)


def load_gate(ws: Workspace, suite: str) -> dict | None:
    path = ws.gate_path_for(suite)
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def eligible(gate: dict | None) -> dict[str, tuple[str, str, str]]:
    """{family_side: (verdict, parameter pick, priority rule)} for setups that could get tickets."""
    out = {}
    for fs, r in (gate or {}).get("results", {}).items():
        if r.get("verdict") in (TRADABLE, PROMISING) and r.get("current_pick"):
            out[fs] = (r["verdict"], r["current_pick"], r.get("current_rule") or "first")
    return out


def default_day(now: pd.Timestamp) -> dt.date:
    """Today once the session is over, otherwise the previous weekday."""
    minute = now.hour * 60 + now.minute
    if now.weekday() < 5 and minute >= SESSION_DONE:
        return now.date()
    d = now.date() - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


# ---- one session -------------------------------------------------------------------------------------

def _frame(ws: Workspace, cfg: dict, symbol: str, day: dt.date, now: pd.Timestamp, master: dict | None,
           log) -> pd.DataFrame | None:
    frame = data.load_cached(dataset.history_folder(ws, cfg), symbol)
    lo = pd.Timestamp(day - dt.timedelta(days=HISTORY_DAYS), tz=IST)
    hi = pd.Timestamp(day + dt.timedelta(days=1), tz=IST)
    if frame is not None:
        frame = frame[(frame.index >= lo) & (frame.index < hi)]
    have = frame is not None and (np.array(frame.index.date) == day).any()
    if not have and dataset.source(cfg) == "upstox" and master is not None:
        key = upstox.instrument_key(symbol, master)
        if key is not None:
            try:
                bars = upstox.intraday(key) if day == now.date() else upstox.history(key, day, day, log=lambda m: None)
            except upstox.SourceError as exc:
                log(f"  {symbol}: no bars for {day} ({exc})")
                bars = None
            if bars is not None and not bars.empty:
                bars = bars[np.array(bars.index.date) == day]
                frame = pd.concat([frame, bars]) if frame is not None else bars
                frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    return frame


def session(ws: Workspace, cfg: dict, symbols: list[str], day: dt.date, suite: str, now: pd.Timestamp,
            log=print) -> tuple[list, dict]:
    """Every symbol's bars for `day` (with the look-back the setups need) and the index's."""
    bar_min = SUITES[suite]["bar_min"]
    om = dataset.open_minutes(cfg)
    master = None
    if dataset.source(cfg) == "upstox":
        try:
            master = upstox.load_master(ws.upstox_master_path)
        except upstox.SourceError as exc:
            log(f"  Upstox instrument list unavailable ({exc}); using cached bars only.")
    out, index_days = [], {}
    for sym in symbols + [INDEX_SYMBOL]:
        frame = _frame(ws, cfg, sym, day, now, master, log)
        if frame is None or frame.empty:
            continue
        if suite == "1h" and dataset.source(cfg) == "upstox":
            frame = resample_hourly(frame)
        days = [d for d in split_days(sym, frame, bar_min=bar_min, open_minutes=om) if d.day == day]
        if not days or days[0].n < MIN_BARS_PER_DAY.get(bar_min, 6):
            continue
        if sym == INDEX_SYMBOL:
            index_days[day] = days[0]
        else:
            out.append(days[0])
    rank_relative_volume(out)
    return out, index_days


def members(ws: Workspace, cfg: dict, day: dt.date) -> list[str]:
    current = universe.resolve(cfg, ws, log=lambda m: None)
    mem = membership.for_config(cfg, current)
    if mem is None:
        return current
    return sorted(s for s in mem.members_on(day) if s not in membership.UNAVAILABLE)


def run_day(ws: Workspace, cfg: dict, day: dt.date, now: pd.Timestamp | None = None, log=print) -> pd.DataFrame:
    """Forward-test one session and store it (re-running a day replaces that day's rows)."""
    now = now or pd.Timestamp.now(tz=IST)
    if day > now.date() or (day == now.date() and now.hour * 60 + now.minute < SESSION_DONE):
        log(f"  {day}: the session is not over yet.")
        return pd.DataFrame(columns=COLUMNS)
    symbols = members(ws, cfg, day)
    arm = cfg.get("armour", {})
    blackout = events.load_blackout(ws) if arm.get("skip_results_days") else {}
    parts, orders_all, rules_by_suite = [], [], {}
    for suite in SUITES:
        gate = load_gate(ws, suite)
        elig = eligible(gate)
        if not elig:
            continue
        last = str(gate.get("meta", {}).get("last_day", ""))
        if last and str(day) <= last:
            log(f"  {suite}: {day} is inside the backtest's data (to {last}), so it is not a forward day.")
            continue
        days, index_days = session(ws, cfg, symbols, day, suite, now, log)
        if not days:
            log(f"  {suite}: no bars for {day} (holiday, or data not available yet).")
            continue
        rules = Rules.from_config(cfg, suite)
        rules_by_suite[suite] = rules
        filters = Filters(stress_pct=arm.get("market_stress_pct") or None, index_days=index_days, blackout=blackout)
        setups = {setup_from_id(pick): (fs, rule) for fs, (_v, pick, rule) in elig.items()}
        orders: list = []
        trades, _skipped, _ = backtest(days, list(setups), rules, filters, orders_out=orders)
        top = int(cfg.get("priority", {}).get("in_play_top", 10))
        rule_of = {fs: rule for fs, (_v, _p, rule) in elig.items()}
        if not trades.empty:
            trades = trades.assign(suite=suite, rule=trades["fs"].map(rule_of),
                                   gate_generated_at=gate.get("generated_at", ""), gate_last_day=last)
            keep = np.zeros(len(trades), dtype=bool)
            for fs, rule in rule_of.items():
                m = (trades["fs"] == fs).to_numpy()
                if m.any():
                    keep[m] = priority.allowed(trades[m], rule, top)
            trades["_allowed"] = keep
            parts.append(trades)
        if orders:
            o = pd.DataFrame(orders)
            ok = np.zeros(len(o), dtype=bool)
            for fs, rule in rule_of.items():
                m = (o["fs"] == fs).to_numpy()
                if m.any():
                    ok[m] = priority.allowed(o[m], rule, top)
            orders_all.append(o[ok])
    if not parts:
        log(f"  {day}: no forward signals.")
        _replace_day(ws, day, pd.DataFrame(columns=COLUMNS))
        return pd.DataFrame(columns=COLUMNS)
    allt = pd.concat(parts, ignore_index=True)
    allowed_t = allt[allt["_allowed"]]
    rules_any = rules_by_suite.get("5m") or next(iter(rules_by_suite.values()))
    taken, _daily = simulate_account(allowed_t, rules_any, cfg, None,
                                     pd.concat(orders_all, ignore_index=True) if orders_all else None)
    allt["taken"] = allt.index.isin(taken.index)
    allt["date"] = str(day)
    rows = allt[COLUMNS]
    _replace_day(ws, day, rows)
    acct = rows[rows["taken"]]
    log(f"  {day}: {len(rows)} forward signal(s); your account would have taken {len(acct)}, "
        f"Rs {acct['pnl_net'].sum():+.2f} after costs.")
    return rows


def _runs_path(ws: Workspace):
    return ws.root / "forward_runs.json"


def runs(ws: Workspace) -> dict:
    """{session date: gate versions it was forward-tested with}."""
    path = _runs_path(ws)
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _mark_run(ws: Workspace, day: dt.date) -> None:
    done = runs(ws)
    done[str(day)] = {suite: (load_gate(ws, suite) or {}).get("generated_at", "") for suite in SUITES}
    with open(_runs_path(ws), "w", encoding="utf-8") as fh:
        json.dump(done, fh, indent=1)


def _replace_day(ws: Workspace, day: dt.date, rows: pd.DataFrame) -> None:
    _mark_run(ws, day)
    df = load(ws)
    df = df[df["date"] != str(day)]
    parts = [p for p in (df, rows) if p is not None and not p.empty]
    _save(ws, pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLUMNS))


def pending_days(ws: Workspace, now: pd.Timestamp, skip_done: bool = False) -> list[dt.date]:
    """Weekdays after the gate's data up to the latest finished session (with `skip_done`, only
    those not yet forward-tested with today's gate)."""
    lasts = []
    for suite in SUITES:
        gate = load_gate(ws, suite)
        if gate and eligible(gate) and gate.get("meta", {}).get("last_day"):
            lasts.append(dt.date.fromisoformat(str(gate["meta"]["last_day"])))
    if not lasts:
        return []
    d, end = min(lasts) + dt.timedelta(days=1), default_day(now)
    done = runs(ws) if skip_done else {}
    current = {suite: (load_gate(ws, suite) or {}).get("generated_at", "") for suite in SUITES}
    out = []
    while d <= end:
        if d.weekday() < 5 and not (skip_done and done.get(str(d)) == current):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


# ---- drift kill switch -----------------------------------------------------------------------------

def _p_value(oos_r: list, fwd: pd.DataFrame, n_sims: int = 4000, seed: int = 5) -> float:
    """How often the backtest's unseen-data days, drawn as many times as there are forward days,
    give an average per trade at or below the forward average."""
    base = pd.DataFrame(oos_r, columns=["date", "r"]).groupby("date")["r"].agg(["sum", "count"])
    if base.empty or fwd.empty:
        return float("nan")
    sums, counts = base["sum"].to_numpy(float), base["count"].to_numpy(float)
    n_days = int(fwd["date"].nunique())
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(sums), size=(n_sims, n_days))
    sim = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    return float((sim <= float(fwd["r_net"].mean()) + 1e-12).mean())


def drift(ws: Workspace, cfg: dict, now: pd.Timestamp | None = None) -> dict:
    """Compare forward results with the backtest for every setup that has both. Writes drift.json
    and returns {"setups": {...}, "changes": [(suite:fs, old status, new status)]}."""
    now = now or pd.Timestamp.now(tz=IST)
    fc = cfg.get("forward", {})
    min_trades, min_days = int(fc.get("min_trades", 20)), int(fc.get("min_days", 10))
    suspend_p, warn_p = float(fc.get("suspend_p", 0.05)), float(fc.get("warn_p", 0.20))
    fwd = load(ws)
    old = load_drift(ws).get("setups", {})
    setups = {}
    for suite in SUITES:
        gate = load_gate(ws, suite)
        for fs, r in (gate or {}).get("results", {}).items():
            oos_r = r.get("oos_r")
            if not oos_r:
                continue
            key = f"{suite}:{fs}"
            f = fwd[(fwd["suite"] == suite) & (fwd["fs"] == fs)] if not fwd.empty else fwd
            n, n_days = int(len(f)), int(f["date"].nunique()) if len(f) else 0
            expected = float(np.mean([x[1] for x in oos_r]))
            p = _p_value(oos_r, f) if n else float("nan")
            if n == 0:
                status = "waiting"
            elif n >= min_trades and n_days >= min_days and p < suspend_p:
                status = "suspended"
            elif n >= min_trades and n_days >= min_days and p < warn_p:
                status = "warning"
            elif n < min_trades or n_days < min_days:
                status = "collecting"
            else:
                status = "ok"
            taken = f[f["taken"]] if n else f
            setups[key] = {
                "suite": suite, "fs": fs, "label": r.get("label", fs), "verdict": r.get("verdict"),
                "forward_trades": n, "forward_days": n_days,
                "forward_mean_r": float(f["r_net"].mean()) if n else None,
                "backtest_mean_r": expected, "p_value": None if p != p else p, "status": status,
                "account_trades": int(len(taken)), "account_pnl_rs": float(taken["pnl_net"].sum()) if n else 0.0,
                "since": str(f["date"].min()) if n else None,
            }
    changes = [(k, (old.get(k) or {}).get("status"), v["status"]) for k, v in setups.items()
               if (old.get(k) or {}).get("status") != v["status"]]
    out = {"checked_at": now.isoformat(timespec="seconds"), "rules": {
        "min_trades": min_trades, "min_days": min_days, "suspend_p": suspend_p, "warn_p": warn_p},
        "setups": setups}
    ws.ensure()
    with open(ws.drift_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    return {**out, "changes": changes}


def load_drift(ws: Workspace) -> dict:
    if not ws.drift_path.exists():
        return {}
    with open(ws.drift_path, encoding="utf-8") as fh:
        return json.load(fh)


def suspended(ws: Workspace) -> dict[str, str]:
    """{"suite:family_side": reason} for setups the drift kill switch has suspended."""
    out = {}
    for key, s in load_drift(ws).get("setups", {}).items():
        if s.get("status") == "suspended":
            out[key] = (f"forward results {s['forward_mean_r']:+.2f}R a trade over {s['forward_trades']} trades vs "
                        f"{s['backtest_mean_r']:+.2f}R in the backtest (chance {s['p_value']:.1%})")
    return out


def describe(d: dict) -> list[str]:
    lines = []
    for key, s in sorted(d.get("setups", {}).items()):
        if s["forward_trades"]:
            lines.append(f"  {s['label']}: {s['status'].upper()} - {s['forward_trades']} forward trades over "
                         f"{s['forward_days']} days, {s['forward_mean_r']:+.2f}R a trade (backtest "
                         f"{s['backtest_mean_r']:+.2f}R); your account Rs {s['account_pnl_rs']:+.2f} from "
                         f"{s['account_trades']} trades" + (f"; chance {s['p_value']:.0%}" if s.get("p_value") is not None else ""))
        else:
            lines.append(f"  {s['label']}: waiting for its first forward signal.")
    return lines
