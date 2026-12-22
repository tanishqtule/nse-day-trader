"""Trade journal, trade tickets with PASS/BLOCK risk checks, paper settlement and readiness."""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

from . import dataset
from .config import Workspace
from .costs import round_trip
from .engine import Rules, exit_path, stop_entry_fill
from .setups import Signal
from .stats import profit_factor
from .validate import PROMISING, TRADABLE

COLUMNS = ["id", "opened_at", "mode", "suite", "date", "symbol", "fs", "setup_id", "side", "qty",
           "entry_mode", "trigger", "valid_until_minute", "entry", "stop", "stop_dist", "target",
           "target_r", "entry_minute", "status", "exit", "exit_at", "reason", "costs", "pnl_net",
           "r_net", "risk_rs", "rule_break", "notes",
           # price check: what your broker app showed (paper) or what you got (live), and the
           # model's reference price for the same fill (bar open or stop trigger, before slippage)
           "seen_entry", "seen_exit", "model_ref"]
TEXT = ["opened_at", "mode", "suite", "date", "symbol", "fs", "setup_id", "side", "entry_mode", "status",
        "exit_at", "reason", "notes"]
ACTIVE = ("open", "pending")


def _typed(df: pd.DataFrame) -> pd.DataFrame:
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = np.nan
    df = df[COLUMNS].copy()
    for col in TEXT:
        df[col] = df[col].astype(object).where(df[col].notna(), "").astype(str).astype(object)
    for col in [c for c in COLUMNS if c not in TEXT]:
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    df.loc[df["suite"] == "", "suite"] = "5m"
    df.loc[df["entry_mode"] == "", "entry_mode"] = "market"
    return df


def load(ws: Workspace) -> pd.DataFrame:
    if not ws.journal_path.exists():
        return _typed(pd.DataFrame(columns=COLUMNS))
    return _typed(pd.read_csv(ws.journal_path, dtype=str, keep_default_na=False, na_values=[""]))


def save(ws: Workspace, df: pd.DataFrame) -> None:
    ws.ensure()
    df[COLUMNS].to_csv(ws.journal_path, index=False, encoding="utf-8")


def day_state(df: pd.DataFrame, day: str) -> dict:
    today = df[df["date"] == day]
    closed = today[today["status"] == "closed"].sort_values("exit_at")
    consec = 0
    for pnl in closed["pnl_net"]:
        consec = consec + 1 if pnl < 0 else 0
    active = today[today["status"].isin(ACTIVE)]
    price = active["entry"].where(active["entry"].notna(), active["trigger"])
    return {
        "trades": int(len(today[today["status"].isin(("open", "pending", "closed"))])),
        "realized": float(closed["pnl_net"].sum()) if len(closed) else 0.0,
        "consecutive_losses": consec,
        "open_symbols": set(active["symbol"]),
        "open_notional": float((active["qty"] * price).sum()) if len(active) else 0.0,
    }


def readiness_ok(ws: Workspace) -> bool:
    path = ws.root / "readiness.json"
    if not path.exists():
        return False
    with open(path, encoding="utf-8") as fh:
        return bool(json.load(fh).get("passed"))


def risk_checks(cfg: dict, rules: Rules, cand: dict, state: dict, now: pd.Timestamp,
                live_ready: bool, armour_state: dict | None = None) -> list[tuple[str, bool, str]]:
    minute = now.hour * 60 + now.minute
    expires = pd.Timestamp(cand["expires_at"])
    loss_limit = rules.capital * float(cfg["daily_loss_limit_pct"]) / 100.0
    armour = cfg.get("armour", {})
    verdict_ok = cand["verdict"] == TRADABLE or (
        cfg["mode"] == "paper" and cfg.get("allow_promising_in_paper") and cand["verdict"] == PROMISING)
    win_start = int(cand.get("window_start_min", rules.first_entry_min))
    win_end = int(cand.get("window_end_min", rules.last_entry_min))
    move = cand.get("market_move")
    stress_limit = float(armour.get("market_stress_pct", 0) or 0)
    if stress_limit:
        calm_ok = move is not None and abs(move) * 100 < stress_limit
        calm_msg = (f"NIFTY 50 {move*100:+.2f}% from yesterday's close (limit +/-{stress_limit:.1f}%)"
                    if move is not None else "NIFTY 50 data unavailable, so the stress check cannot pass")
    else:
        calm_ok, calm_msg = True, "market-stress filter switched off"
    max_lag = float(armour.get("max_data_lag_min", 3.0))
    lag = cand.get("data_lag_min")
    st = armour_state or {}
    checks = [
        ("setup allowed", verdict_ok,
         f"setup verdict is {cand['verdict']}" + ("" if verdict_ok else "; only TRADABLE setups may be traded live")),
        ("live readiness", cfg["mode"] == "paper" or live_ready,
         "not needed in paper mode" if cfg["mode"] == "paper" else
         ("paper results passed the readiness check" if live_ready else
          "live mode needs a passed `readiness` check first")),
        ("not suspended by drift", cand.get("drift") != "suspended",
         "forward results are within the backtest's range" if cand.get("drift") != "suspended" else
         f"drift kill switch: {cand.get('drift_note') or 'forward results fell below the backtest'}"),
        ("not halted", not st.get("halted"),
         "no halt active" if not st.get("halted") else "trading is halted; run `status` for the reason"),
        ("cool-down over", not st.get("cooldown_until"),
         "no recent loss" if not st.get("cooldown_until") else
         f"wait until {pd.Timestamp(st['cooldown_until']):%H:%M} after your last losing trade"),
        ("signal still fresh", now <= expires, f"act before {expires.strftime('%H:%M')} or skip it"),
        ("entry window", win_start <= minute <= win_end,
         f"entries allowed {win_start // 60:02d}:{win_start % 60:02d}-{win_end // 60:02d}:{win_end % 60:02d}"),
        ("market calm", calm_ok, calm_msg),
        ("no results today", not cand.get("results_day"),
         "no results due" if not cand.get("results_day") else "results day or the day after: skip this stock"),
        ("fresh prices", lag is not None and lag <= max_lag,
         f"prices {lag:.1f} min old (max {max_lag:.0f})" if lag is not None else "price age unknown"),
        ("trades today", state["trades"] < int(cfg["max_trades_per_day"]),
         f"{state['trades']} of {cfg['max_trades_per_day']} used"),
        ("daily loss limit", state["realized"] > -loss_limit,
         f"realized today {state['realized']:+.2f}, limit -{loss_limit:.2f}"),
        ("losing streak", state["consecutive_losses"] < int(cfg["max_consecutive_losses"]),
         f"{state['consecutive_losses']} losses in a row today"),
        ("not already in this stock", cand["symbol"] not in state["open_symbols"], cand["symbol"]),
        ("cash available", state["open_notional"] + cand["notional"] <= rules.buying_power + 1e-6,
         f"needs Rs {cand['notional']:,.0f}, free Rs {rules.buying_power - state['open_notional']:,.0f}"),
        ("costs vs risk", cand["cost_r"] <= rules.max_cost_to_risk,
         f"costs are {cand['cost_r']*100:.0f}% of the money at risk (max {rules.max_cost_to_risk*100:.0f}%)"),
    ]
    wanted = cfg.get("data_source", "upstox")
    used = cand.get("data_source", wanted)
    if str(cand.get("fs", "")).startswith("stocks_in_play"):
        checks.append(("same data as the backtest", used == wanted,
                       f"prices from {used}" + ("" if used == wanted else
                                                f"; the backtest used {wanted}, whose opening volume differs")))
    return checks


def ticket_text(cand: dict, checks: list, mode: str) -> str:
    long = cand["side"] == "long"
    act, exit_act = ("BUY", "SELL") if long else ("SELL (short)", "BUY back")
    passed = all(ok for _, ok, _ in checks)
    lines = [
        f"TICKET #{cand['id']}  [{mode.upper()}]  {'PASS' if passed else 'BLOCK'}",
        f"{cand['symbol']}  {cand['label']}  (verdict {cand['verdict']})",
    ]
    if cand.get("entry_mode") == "stop":
        until = f"{int(cand['valid_until_minute']) // 60:02d}:{int(cand['valid_until_minute']) % 60:02d}"
        lines += [
            f"Stock in play today (relative volume {cand.get('rvol', float('nan')):.1f}x). Place the order now; "
            f"cancel it if it has not filled by {until} IST.",
            "",
            f"1. {act} {cand['qty']} {cand['symbol']}, product Intraday (MIS), STOP order (SL-M) with trigger "
            f"Rs {cand['trigger']:,.2f}",
            f"2. As soon as it fills: stop-loss SL-M {exit_act} {cand['qty']} at fill "
            f"{'-' if long else '+'} Rs {cand['stop_dist']:,.2f} (about Rs {cand['stop']:,.2f} if it fills at the trigger)",
        ]
    else:
        lines += [
            f"Signal on the {cand['signal_time']} bar; enter before {pd.Timestamp(cand['expires_at']).strftime('%H:%M')} IST",
            "",
            f"1. {act} {cand['qty']} {cand['symbol']}, product Intraday (MIS), market order (~Rs {cand['est_entry']:,.2f})",
            f"2. Stop-loss: SL-M {exit_act} {cand['qty']} at trigger Rs {cand['stop']:,.2f}",
        ]
    if cand.get("target") and np.isfinite(cand["target"]):
        lines.append(f"3. Target: Rs {cand['target']:,.2f}. Use a bracket/OCO order if your broker has one. If not, keep "
                     "only the stop live and exit at the target by hand; never leave a stop and a target order both live without OCO.")
    else:
        lines.append("3. No target: hold until the stop or the square-off time.")
    lines += [
        f"4. Square off anything still open at {cand['square_off']} IST, before your broker's auto square-off "
        f"({cand.get('broker_cutoff', '?')}, which costs about Rs {cand.get('broker_cutoff_charge', 0):.0f} per position).",
        "",
        f"Money at risk at the stop: Rs {cand['risk_rs']:,.2f} + costs about Rs {cand['est_cost']:,.2f}",
    ]
    if cand.get("priority_note"):
        lines.append(f"Signal priority: {cand['priority_note']}")
    if mode == "paper":
        lines.append("Price check: note the price your broker app shows right now and add it with "
                     f"`ticket {cand['id']} --take --seen <price>`.")
    if cand.get("target") and np.isfinite(cand["target"]) and cand.get("target_profit_rs") is not None:
        lines.append(f"If the target fills: about Rs {cand['target_profit_rs']:,.2f} after costs")
    lines += ["", "Checks:"]
    lines += [f"  [{'ok' if ok else 'NO'}] {name}: {msg}" for name, ok, msg in checks]
    lines += ["", "Prices are rounded to NSE tick sizes. Confirm them in your broker app first."]
    return "\n".join(lines)


def take(ws: Workspace, cfg: dict, cand: dict, checks: list, fill: float | None, force: bool,
         now: pd.Timestamp, seen: float | None = None) -> dict:
    passed = all(ok for _, ok, _ in checks)
    if not passed and not force:
        raise SystemExit("Ticket is BLOCKED. Not recorded. (Use --force only to log a trade you already took; "
                         "it will be marked as a rule break.)")
    df = load(ws)
    next_id = int(df["id"].max()) + 1 if len(df) and df["id"].notna().any() else 1
    sgn = 1 if cand["side"] == "long" else -1
    stop_order = cand.get("entry_mode") == "stop"
    row = {
        "id": next_id, "opened_at": now.isoformat(timespec="seconds"), "mode": cfg["mode"],
        "suite": cand.get("suite", "5m"), "date": str(now.date()), "symbol": cand["symbol"], "fs": cand["fs"],
        "setup_id": cand["setup_id"], "side": cand["side"], "qty": int(cand["qty"]),
        "entry_mode": "stop" if stop_order else "market",
        "trigger": float(cand["trigger"]) if stop_order else np.nan,
        "valid_until_minute": float(cand.get("valid_until_minute", np.nan)) if stop_order else np.nan,
        "stop_dist": float(cand.get("stop_dist", np.nan)) if stop_order else np.nan,
        "target_r": float(cand.get("target_r", 0.0)),
        "entry_minute": int(cand["signal_minute"]) + int(cand.get("bar_min", 5)),
        "exit": np.nan, "exit_at": "", "reason": "", "costs": np.nan, "pnl_net": np.nan, "r_net": np.nan,
        "rule_break": 0 if passed else 1, "notes": "",
        "seen_entry": float(seen) if seen is not None else (float(fill) if fill is not None else np.nan),
        "seen_exit": np.nan, "model_ref": np.nan,
    }
    if stop_order and fill is None:
        if cfg["mode"] == "live":
            raise SystemExit("A stop order is recorded once it fills: run ticket again with --take --fill <price>.")
        row.update({"status": "pending", "entry": np.nan, "stop": np.nan, "target": np.nan, "risk_rs": np.nan})
    else:
        entry = float(fill) if fill is not None else float(cand["est_entry"])
        stop = entry - sgn * float(cand["stop_dist"]) if stop_order else float(cand["stop"])
        if sgn * (entry - stop) <= 0:
            raise SystemExit("That fill is already beyond the stop. Do not take this trade.")
        target = entry + sgn * float(cand["target_r"]) * abs(entry - stop) if float(cand.get("target_r", 0)) > 0 else np.nan
        row.update({"status": "open", "entry": entry, "stop": stop, "target": target,
                    "risk_rs": float(abs(entry - stop) * int(cand["qty"]))})
        if stop_order:
            row["entry_minute"] = now.hour * 60 + now.minute
    df = _typed(pd.concat([df, _typed(pd.DataFrame([row]))], ignore_index=True))
    save(ws, df)
    return row


def close(ws: Workspace, cfg: dict, rules: Rules, trade_id: int, exit_price: float, reason: str,
          now: pd.Timestamp) -> dict:
    df = load(ws)
    hit = df.index[(df["id"] == trade_id) & (df["status"] == "open")]
    if len(hit) == 0:
        raise SystemExit(f"No open trade with id {trade_id}.")
    i = hit[0]
    row = df.loc[i]
    costs = round_trip(float(row["entry"]), exit_price, int(row["qty"]), row["side"], rules.fees)["total"]
    sgn = 1 if row["side"] == "long" else -1
    pnl = sgn * (exit_price - float(row["entry"])) * int(row["qty"]) - costs
    risk = float(row["risk_rs"]) or float("nan")
    df.loc[i, ["status", "exit", "exit_at", "reason", "costs", "pnl_net", "r_net", "seen_exit"]] = [
        "closed", exit_price, now.isoformat(timespec="seconds"), reason, costs, pnl, pnl / risk, exit_price]
    save(ws, df)
    return df.loc[i].to_dict()


def record_seen(ws: Workspace, trade_id: int, entry: float | None = None, exit_price: float | None = None) -> dict:
    """Add the price your broker app showed (paper) for a trade's entry and/or exit."""
    df = load(ws)
    hit = df.index[df["id"] == trade_id]
    if len(hit) == 0:
        raise SystemExit(f"No trade with id {trade_id}.")
    if entry is not None:
        df.loc[hit[0], "seen_entry"] = float(entry)
    if exit_price is not None:
        df.loc[hit[0], "seen_exit"] = float(exit_price)
    save(ws, df)
    return df.loc[hit[0]].to_dict()


def settle_paper(ws: Workspace, cfg: dict, rules: Rules, now: pd.Timestamp, log=print) -> int:
    """Settle paper trades from completed sessions using real bars and the backtest's fill rules."""
    df = load(ws)
    todo = df[(df["status"].isin(ACTIVE)) & (df["mode"] == "paper")]
    settled = 0
    for i, row in todo.iterrows():
        suite = row["suite"] or "5m"
        r = Rules.from_config(cfg, suite)
        day = dt.date.fromisoformat(str(row["date"]))
        if day == now.date() and now.hour * 60 + now.minute < r.square_off_min + 5:
            continue  # session not finished for this trade yet
        bars = dataset.day_bars(ws, cfg, row["symbol"], day, suite, now, log)
        if bars is None:
            log(f"  #{int(row['id'])}: no complete session for {row['symbol']} on {day}; try again later")
            continue
        sgn = 1 if row["side"] == "long" else -1
        if row["status"] == "pending":
            until_idx = np.flatnonzero(bars.minute <= float(row["valid_until_minute"]))
            sig = Signal(0, row["side"], float("nan"), float(row["target_r"] or 0), entry_mode="stop",
                         entry_level=float(row["trigger"]), stop_dist=float(row["stop_dist"]),
                         entry_until_idx=int(until_idx[-1]) if until_idx.size else 0)
            fill = stop_entry_fill(bars, sig, r)
            if fill is None:
                df.loc[i, ["status", "reason"]] = ["void", "stop order never triggered"]
                continue
            e, entry = fill
            stop = entry - sgn * float(row["stop_dist"])
            df.loc[i, "model_ref"] = entry / (1 + sgn * r.slip)
        else:
            hits = np.flatnonzero(bars.minute == int(row["entry_minute"]))
            if hits.size == 0:
                df.loc[i, ["status", "reason"]] = ["void", "no entry bar in data"]
                continue
            e = int(hits[0])
            entry = float(bars.o[e]) * (1 + sgn * r.slip)
            df.loc[i, "model_ref"] = float(bars.o[e])
            stop = float(row["stop"])
            if sgn * (entry - stop) <= 0:
                df.loc[i, ["status", "reason"]] = ["void", "opened beyond the stop; would not be entered"]
                continue
        target_r = float(row["target_r"]) if pd.notna(row["target_r"]) else 0.0
        target = entry + sgn * target_r * abs(entry - stop) if target_r > 0 else None
        _, px, reason, exit_min = exit_path(bars, e, row["side"], stop, target, r.square_off_min, r.slip)
        qty = int(row["qty"])
        costs = round_trip(entry, px, qty, row["side"], r.fees)["total"]
        pnl = sgn * (px - entry) * qty - costs
        risk = abs(entry - stop) * qty
        df.loc[i, ["entry", "stop", "status", "exit", "exit_at", "reason", "costs", "pnl_net", "r_net", "risk_rs",
                   "entry_minute"]] = [entry, stop, "closed", px, bars.ts(exit_min).isoformat(), reason, costs,
                                       pnl, pnl / risk, risk, int(bars.minute[e])]
        settled += 1
    save(ws, df)
    return settled


def _model_ref_from_bars(bars, row) -> float | None:
    """The model's pre-slippage fill reference for a recorded trade: the entry bar's open, or the
    stop-order trigger (or a worse open that gapped through it)."""
    if row["entry_mode"] == "stop" and pd.notna(row["trigger"]):
        trig = float(row["trigger"])
        for j in range(bars.n):
            if row["side"] == "long" and bars.h[j] >= trig:
                return max(trig, float(bars.o[j]))
            if row["side"] == "short" and bars.l[j] <= trig:
                return min(trig, float(bars.o[j]))
        return None
    hits = np.flatnonzero(bars.minute == int(row["entry_minute"]))
    return float(bars.o[int(hits[0])]) if hits.size else None


def price_check(ws: Workspace, cfg: dict, now: pd.Timestamp | None = None, log=print) -> dict:
    """Compare the prices you saw or got with the prices the model assumes.

    Slippage here is adverse movement from the model's reference price (bar open or stop trigger),
    in basis points (1 bp = 0.01%). The backtests assume `slippage_bps` per fill; if your median is
    worse, raise slippage_bps and re-run the backtest."""
    now = now or pd.Timestamp.now(tz="Asia/Kolkata")
    df = load(ws)
    todo = df[df["seen_entry"].notna() & df["model_ref"].isna() & df["status"].isin(("open", "closed"))]
    changed = False
    for i, row in todo.iterrows():
        day = dt.date.fromisoformat(str(row["date"]))
        if day == now.date() and now.hour * 60 + now.minute < 15 * 60 + 35:
            continue
        bars = dataset.day_bars(ws, cfg, row["symbol"], day, row["suite"] or "5m", now, log)
        ref = _model_ref_from_bars(bars, row) if bars is not None else None
        if ref:
            df.loc[i, "model_ref"] = ref
            changed = True
    if changed:
        save(ws, df)
    rows = df[df["seen_entry"].notna() & df["model_ref"].notna() & (df["model_ref"] > 0)]
    sgn = np.where(rows["side"] == "long", 1.0, -1.0)
    bps = sgn * (rows["seen_entry"] - rows["model_ref"]) / rows["model_ref"] * 1e4
    model = float(cfg["slippage_bps"])
    need = int(cfg.get("readiness", {}).get("min_price_checks", 10))
    n = int(len(bps))
    median = float(np.median(bps)) if n else float("nan")
    out = {"n": n, "need": need, "model_bps": model, "median_bps": median,
           "mean_bps": float(np.mean(bps)) if n else float("nan"),
           "worst_bps": float(np.max(bps)) if n else float("nan"),
           "by_mode": {m: int((rows["mode"] == m).sum()) for m in ("paper", "live")},
           "ok": n >= need and median <= model,
           "suggested_slippage_bps": float(np.ceil(median)) if n and median > model else None}
    return out


def readiness(ws: Workspace, cfg: dict) -> dict:
    df = load(ws)
    paper = df[(df["mode"] == "paper") & (df["status"] == "closed")]
    need_n = int(cfg["readiness"]["min_paper_trades"])
    need_days = int(cfg["readiness"]["min_paper_days"])
    n = int(len(paper))
    days = int(paper["date"].nunique()) if n else 0
    mean_r = float(paper["r_net"].mean()) if n else float("nan")
    pf = profit_factor(paper["pnl_net"].to_numpy(dtype=float)) if n else float("nan")
    breaks = int(df["rule_break"].fillna(0).astype(int).sum()) if len(df) else 0
    pc = price_check(ws, cfg, log=lambda m: None)
    checks = {
        f"at least {need_n} closed paper trades": n >= need_n,
        f"across at least {need_days} trading days": days >= need_days,
        "average result after costs is positive": n > 0 and mean_r > 0,
        "profit factor at least 1.10": n > 0 and pf >= 1.10,
        "no rule breaks logged": breaks == 0,
        f"price check: {pc['need']}+ recorded broker prices, median slippage within the model's "
        f"{pc['model_bps']:.0f} bp": pc["ok"],
    }
    result = {"passed": all(checks.values()), "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
              "paper_trades": n, "paper_days": days, "mean_r": mean_r, "profit_factor": pf,
              "total_pnl_rs": float(paper["pnl_net"].sum()) if n else 0.0, "rule_breaks": breaks,
              "price_check": pc, "checks": checks}
    with open(ws.root / "readiness.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1, default=lambda o: None if isinstance(o, float) and o != o else str(o))
    return result
