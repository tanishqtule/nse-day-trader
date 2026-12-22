"""Command line: python scripts/ndt.py <command> [options]"""
from __future__ import annotations

import argparse
import sys
from collections import Counter

import pandas as pd

from . import (__version__, armour, autopilot, dashboard, data, dataset, events, forward, journal, live, notify,
               planner, realism, schedule, universe, upstox)
from .config import Workspace, load_config, save_config
from .costs import PRESETS, breakeven_table, fees_from_config
from .data import IST
from .engine import ORDER_COLUMNS, Filters, Rules, backtest
from .report import (LABEL, SUITE_NAME, build_payload, console_summary, cost_snapshot, html_report,
                     markdown_report, save_gate)
from .setups import build_grid
from .validate import evaluate_all


def _ws(args) -> Workspace:
    return Workspace(args.workspace).ensure()


def cmd_init(args) -> None:
    ws = _ws(args)
    over = {}
    for key in ("capital", "broker", "leverage", "mode"):
        val = getattr(args, key)
        if val is not None:
            over[key] = val
    if args.risk is not None:
        over["risk_per_trade_pct"] = args.risk
    cfg = save_config(ws, over)
    fees = fees_from_config(cfg)
    print(f"Workspace: {ws.root}")
    print(f"Capital Rs {cfg['capital']:,.0f}, broker {cfg['broker']}, leverage {cfg['leverage']}x, "
          f"risk {cfg['risk_per_trade_pct']}% per trade, mode {cfg['mode']}.")
    print(f"Positions square off at {cfg['square_off_time']}; {fees.name} auto squares off NIFTY 50 stocks from "
          f"{fees.auto_square_off} for about Rs {fees.auto_square_off_charge:.0f} a position.")
    print("Edit config.json there for anything else. Next: fetch, then backtest.")


def cmd_costs(args) -> None:
    cfg = load_config(_ws(args))
    sizes = args.size or [1000, 2000, 5000, 10000, 25000]
    rows = breakeven_table(sizes, list(PRESETS))
    head = f"{'Trade value':>12}" + "".join(f"{PRESETS[k].name:>20}" for k in PRESETS)
    print("Round-trip cost of one intraday trade (buy + sell), and the move needed to break even:\n")
    print(head)
    for r in rows:
        print(f"{'Rs ' + format(int(r['trade_value']), ','):>12}" +
              "".join(f"{'Rs ' + format(r[k], '.2f') + ' (' + format(r[k + '_pct'], '.2f') + '%)':>20}" for k in PRESETS))
    print("\nAuto square-off for NIFTY 50 (closing-auction) stocks, and its charge:")
    for fees in PRESETS.values():
        print(f"  {fees.name:8} {fees.auto_square_off}  about Rs {fees.auto_square_off_charge:.0f} per position or order")
    fees = fees_from_config(cfg)
    print(f"\nYour broker setting: {fees.name}. Fees checked {fees.verified} at {fees.source}.")
    print("Statutory charges (STT, exchange, SEBI, GST, stamp duty) are the same at every broker.")
    if fees.amc_annual:
        print(f"{fees.name} also charges about Rs {fees.amc_annual:,.0f} a year account maintenance.")


def cmd_fetch(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    if args.source:
        cfg = dict(cfg, data_source=args.source)
    if args.refresh_universe:
        universe.resolve(cfg, ws, refresh=True)
    symbols, _ = dataset.backtest_universe(ws, cfg)
    res = dataset.fetch_history(ws, cfg, symbols=symbols)
    folder = dataset.history_folder(ws, cfg) if res.get("source") == cfg["data_source"] else ws.data_dir
    sample = data.load_cached(folder, symbols[0]) if symbols else None
    if sample is not None and not sample.empty:
        days = sorted(set(sample.index.date))
        print(f"  {res.get('source', '?')} data: {symbols[0]} covers {len(days)} days ({days[0]} to {days[-1]}).")
    if cfg["armour"].get("skip_results_days"):
        payload = events.refresh(ws, symbols, force=args.refresh_events)
        n_hist = sum(len(v) for v in payload.get("yahoo", {}).values())
        n_next = sum(len(v) for v in payload.get("nse", {}).values())
        print(f"Results calendar: {n_hist} past/upcoming dates from Yahoo, {n_next} upcoming board meetings from NSE.")


def _late_entry_fn(ws: Workspace, cfg: dict, rules: Rules, log=print):
    """The late-entry test for the gate (realism.py), or None when it is switched off."""
    real = cfg.get("realism", {})
    if not real.get("late_entry", True):
        return None
    delays = tuple(int(d) for d in real.get("late_entry_minutes", [1, 2]))
    sample = int(real.get("late_entry_sample", 300))

    def run(fs: str, oos: pd.DataFrame) -> dict:
        if dataset.source(cfg) != "upstox":
            return {"skipped_reason": "needs Upstox 1-minute bars (data_source is yahoo)"}
        picked = realism.sample_trades(oos, sample)
        if picked is None or picked.empty:
            return {"skipped_reason": "stop-order setup: entries are placed in advance, so there is no delay"}
        pairs = sorted({(t.symbol, t.date) for t in picked.itertuples(index=False)})
        log(f"  late-entry test: {LABEL.get(fs, fs)}, {len(picked)} trades re-run on 1-minute bars")
        try:
            dataset.prefetch_minutes(ws, cfg, pairs, log=log)
        except upstox.SourceError as exc:
            return {"skipped_reason": f"1-minute bars unavailable: {exc}"}
        return realism.late_entry(oos, lambda s_, d_: dataset.minute_bars(ws, cfg, s_, d_, log=lambda m: None),
                                  rules, delays=delays, sample=sample, log=log)
    return run


def _run_suite(ws: Workspace, cfg: dict, symbols: list[str], suite: str, save_trades: bool, mem=None) -> dict | None:
    days, used, index_days = dataset.load_days(ws, cfg, symbols, suite, mem)
    if not days:
        print(f"\n{SUITE_NAME[suite]}: no cached data. Run `fetch` first.")
        return None
    uniq = sorted({d.day for d in days})
    wf = cfg["walk_forward"] if suite == "5m" else cfg["hourly"]["walk_forward"]
    need = int(wf["train_days"]) + int(wf["test_days"])
    if len(uniq) < need:
        print(f"\n{SUITE_NAME[suite]}: need at least {need} trading days of data; have {len(uniq)}.")
        return None
    rules = Rules.from_config(cfg, suite)
    arm = cfg["armour"]
    filters = Filters(stress_pct=arm.get("market_stress_pct") or None, index_days=index_days,
                      blackout=events.load_blackout(ws) if arm.get("skip_results_days") else {})
    if arm.get("skip_results_days") and not filters.blackout:
        print("  results calendar missing: results days are NOT being skipped in this run (run `fetch`).")
    if not index_days:
        print("  NIFTY 50 index bars missing: the market-stress filter and the with-market rule are off in this run.")
    grid = build_grid(suite=suite)
    print(f"\nBacktesting {len(grid)} setup variants ({SUITE_NAME[suite]}, {dataset.source(cfg)} data) on "
          f"{len(used)} stocks x {len(uniq)} days...")
    order_rows: list = []
    trades, skipped, cost_log = backtest(days, grid, rules, filters, orders_out=order_rows)
    orders = pd.DataFrame.from_records(order_rows, columns=ORDER_COLUMNS)
    results = evaluate_all(trades, uniq, cfg, rules, cost_log, suite, orders=orders,
                           late_entry_fn=_late_entry_fn(ws, cfg, rules), index_days=index_days)
    sk = Counter()
    for (fs, why), count in skipped.items():
        sk[why.replace("_", " ")] += count
    typical = float(trades["notional"].median()) if len(trades) else min(rules.buying_power, 2000.0)
    meta = {
        "suite": suite, "symbols": len(used), "days": len(uniq), "first_day": str(uniq[0]), "last_day": str(uniq[-1]),
        "trades": int(len(trades)), "skipped": dict(sk),
        "skipped_text": ", ".join(f"{k} {v:,}" for k, v in sk.most_common()) or "none",
        "typical_trade_value": typical, "cost_snapshot": cost_snapshot(cfg, typical),
        "index_days": len(index_days), "data_source": dataset.source(cfg),
        "point_in_time": mem is not None,
    }
    payload = build_payload(results, cfg, meta)
    save_gate(ws.gate_path_for(suite), payload)
    stamp = pd.Timestamp.now(tz=IST).strftime("%Y-%m-%d_%H%M%S") + f"_{cfg['broker']}_{suite}"
    md_path = ws.reports_dir / f"gate_{stamp}.md"
    html_path = ws.reports_dir / f"gate_{stamp}.html"
    md_path.write_text(markdown_report(payload), encoding="utf-8")
    oos = {fs: r["oos_trades"] for fs, r in results.items() if "oos_trades" in r}
    html_path.write_text(html_report(payload, oos), encoding="utf-8")
    if save_trades:
        trades.to_csv(ws.reports_dir / f"trades_{stamp}.csv", index=False)
    print()
    print(console_summary(payload))
    print(f"\nReport: {html_path}\nDetails for Claude: {md_path}")
    return payload


def cmd_backtest(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    symbols, mem = dataset.backtest_universe(ws, cfg)
    suites = ["5m", "1h"] if args.suite == "all" else [args.suite]
    if "1h" in suites and not cfg["hourly"]["enabled"] and args.suite == "all":
        suites.remove("1h")
    for suite in suites:
        _run_suite(ws, cfg, symbols, suite, args.save_trades, mem)


def _print_candidate(c: dict) -> None:
    tgt = f" target {c['target']:.2f}" if c.get("target") else " no target"
    how = f"STOP order @ {c['trigger']:.2f}" if c.get("entry_mode") == "stop" else f"@~{c['est_entry']:.2f}"
    print(f"  #{c['id']} {c['symbol']:<11} {c['side']:<5} {c['label']} [{c['verdict']}] "
          f"qty {c['qty']} {how} stop {c['stop']:.2f}{tgt} risk Rs {c['risk_rs']:.2f} cost Rs {c['est_cost']:.2f}")


def cmd_scan(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    if args.watch:
        live.watch(ws, cfg, on_new=lambda c: (_print_candidate(c), print("    -> python scripts/ndt.py ticket", c["id"])))
        return
    cands = live.scan(ws, cfg)
    if cands:
        print(f"{len(cands)} candidate(s) ({cfg['mode']} mode):")
        for c in cands:
            _print_candidate(c)
        print("Open a ticket with: python scripts/ndt.py ticket <#>")
    else:
        print("No actionable signal right now.")


def cmd_ticket(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    cands = live.load_candidates(ws)
    match = [c for c in cands if c["id"] == args.id]
    if not match:
        raise SystemExit(f"No candidate #{args.id} in the last scan.")
    cand = match[0]
    rules = Rules.from_config(cfg, cand.get("suite", "5m"))
    now = pd.Timestamp.now(tz=IST)
    jdf = journal.load(ws)
    state = journal.day_state(jdf, str(now.date()))
    st = armour.state(ws, cfg, jdf, now)
    checks = journal.risk_checks(cfg, rules, cand, state, now, journal.readiness_ok(ws), st)
    print(journal.ticket_text(cand, checks, cfg["mode"]))
    if args.take:
        row = journal.take(ws, cfg, cand, checks=checks, fill=args.fill, force=args.force, now=now, seen=args.seen)
        print(f"\nRecorded as {cfg['mode']} trade #{row['id']} ({row['status']}).")
        if cfg["mode"] == "paper":
            print("It will be settled automatically from real prices: run `settle` after the session.")
        else:
            print(f"When it closes, log it: python scripts/ndt.py close {row['id']} --exit <price> --reason stop|target|manual|square_off")


def cmd_close(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    df = journal.load(ws)
    suite = (df.loc[df["id"] == args.id, "suite"].tolist() or ["5m"])[0] or "5m"
    row = journal.close(ws, cfg, Rules.from_config(cfg, suite), args.id, args.exit, args.reason, pd.Timestamp.now(tz=IST))
    print(f"Closed #{args.id}: P&L after costs Rs {row['pnl_net']:+.2f} ({row['r_net']:+.2f}R), costs Rs {row['costs']:.2f}.")


def cmd_settle(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    n = journal.settle_paper(ws, cfg, Rules.from_config(cfg), pd.Timestamp.now(tz=IST))
    print(f"Settled {n} paper trade(s).")
    cmd_status(args)


def cmd_status(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    rules = Rules.from_config(cfg)
    df = journal.load(ws)
    now = pd.Timestamp.now(tz=IST)
    today = str(now.date())
    st = journal.day_state(df, today)
    limit = rules.capital * float(cfg["daily_loss_limit_pct"]) / 100.0
    print(f"Mode {cfg['mode']}. Today {today}: {st['trades']}/{cfg['max_trades_per_day']} trades, realized "
          f"Rs {st['realized']:+.2f} (limit -{limit:.2f}), losing streak {st['consecutive_losses']}.")
    arm = armour.state(ws, cfg, df, now)
    lines = armour.describe(arm)
    print("\n".join(lines) if lines else "Armour: no halts, no cool-down.")
    active = df[df["status"].isin(("open", "pending"))]
    for _, r in active.iterrows():
        price = f"@ {r['entry']:.2f} stop {r['stop']:.2f}" if r["status"] == "open" else f"stop order @ {r['trigger']:.2f}"
        print(f"  {r['status']} #{int(r['id'])} {r['mode']} {r['date']} {r['symbol']} {r['side']} {int(r['qty'])} {price}")
    closed = df[df["status"] == "closed"]
    for mode in ("paper", "live"):
        sub = closed[closed["mode"] == mode]
        if len(sub):
            print(f"All {mode} trades: {len(sub)} closed, Rs {sub['pnl_net'].sum():+.2f} after costs, "
                  f"average {sub['r_net'].mean():+.2f}R, win rate {(sub['pnl_net'] > 0).mean()*100:.0f}%.")


def cmd_halt(args) -> None:
    ws = _ws(args)
    halt = armour.set_manual_halt(ws, args.reason, args.days)
    print(f"Halted: {halt['reason']}. " + (f"Lifts {halt['until'][:10]}." if halt["until"] else "Run `resume` to lift it."))


def cmd_resume(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    cleared = armour.clear_manual_halt(ws)
    auto = armour.automatic_halts(journal.load(ws), cfg)
    print("Your manual halt is lifted." if cleared else "There was no manual halt.")
    for h in auto:
        print(f"Still halted automatically ({h['kind']}): {h['reason']}. This one lifts on its own at "
              f"{pd.Timestamp(h['until']):%d %b %H:%M}; it cannot be resumed early.")


def cmd_readiness(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    r = journal.readiness(ws, cfg)
    pf = r["profit_factor"]
    pf_text = f"{pf:.2f}" if pf == pf and pf != float("inf") else ("n/a, no losing trades yet" if pf == float("inf") else "n/a")
    mean_text = f"{r['mean_r']:+.2f}R" if r["paper_trades"] else "n/a"
    print(f"Paper trades: {r['paper_trades']} over {r['paper_days']} days, Rs {r['total_pnl_rs']:+.2f}, "
          f"average {mean_text}, profit factor {pf_text}")
    for name, ok in r["checks"].items():
        print(f"  [{'ok' if ok else 'NO'}] {name}")
    if r["passed"]:
        print("PASSED. You may switch to live mode (init --mode live) at the SAME small size. Only TRADABLE setups get live tickets.")
    else:
        print("NOT READY. Stay in paper mode.")


def cmd_import(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    frame = data.import_csv(args.file)
    if args.interval == "5m":
        folder = dataset.history_folder(ws, cfg)
    else:
        folder = ws.data_dir_for("1h")
        if dataset.source(cfg) == "upstox":
            print("Note: with data_source 'upstox', hourly bars are built from 5-minute bars; this import is used "
                  "only if you switch data_source to 'yahoo'.")
    merged = data.save_merged(folder, args.symbol.upper(), frame)
    print(f"Imported {len(frame)} bars for {args.symbol.upper()} ({args.interval}); cache now {len(merged)} bars "
          f"({merged.index[0].date()} to {merged.index[-1].date()}).")


def cmd_seen(args) -> None:
    ws = _ws(args)
    row = journal.record_seen(ws, args.id, entry=args.entry, exit_price=args.exit)
    print(f"Recorded broker prices for #{args.id} {row['symbol']}: entry {row['seen_entry']}, exit {row['seen_exit']}.")


def cmd_pricecheck(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    pc = journal.price_check(ws, cfg)
    if not pc["n"]:
        print("No recorded broker prices yet. When you take a paper ticket, add the price your broker app shows: "
              "ticket N --take --seen <price> (or later: seen ID --entry <price>).")
        return
    print(f"{pc['n']} trade(s) with a recorded price ({pc['by_mode']['paper']} paper, {pc['by_mode']['live']} live).")
    print(f"Against the model's reference price (bar open or stop trigger): median {pc['median_bps']:+.1f} bp, "
          f"mean {pc['mean_bps']:+.1f} bp, worst {pc['worst_bps']:+.1f} bp (positive = worse for you).")
    print(f"The backtests assume {pc['model_bps']:.0f} bp per fill.")
    if pc["suggested_slippage_bps"]:
        print(f"Your real prices are worse than the model. Set \"slippage_bps\": {pc['suggested_slippage_bps']:.0f} in "
              "config.json and re-run backtest. (Raising it is allowed: it makes the test stricter.)")
    elif pc["n"] < pc["need"]:
        print(f"Keep recording: readiness needs {pc['need']} prices.")
    else:
        print("The model's slippage is at least as pessimistic as your real prices. Good.")


def cmd_plan(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    prices = {}
    for sym in universe.resolve(cfg, ws, log=lambda m: None):
        frame = data.load_cached(dataset.history_folder(ws, cfg), sym)
        if frame is not None and not frame.empty:
            prices[sym] = float(frame["close"].iloc[-1])
    caps = sorted(set(args.capital or [int(cfg["capital"]), 5000, 10000, 25000, 50000]))
    print(planner.text(planner.table(cfg, capitals=caps, prices=prices or None)))
    if not prices:
        print("\n(Run fetch to also see how many stocks each account size can afford.)")


def cmd_alerts(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    if args.off:
        save_config(ws, {"alerts": {"ntfy_topic": "", "telegram_bot_token": "", "telegram_chat_id": ""}})
        print("Alerts switched off.")
        return
    if args.setup or args.topic:
        topic = args.topic or cfg["alerts"].get("ntfy_topic") or notify.new_topic()
        cfg = save_config(ws, {"alerts": {"ntfy_topic": topic}})
        print("Phone alerts with ntfy (free, no account):")
        print("  1. Install the ntfy app (Android or iPhone).")
        print(f"  2. Tap +, subscribe to the topic: {topic}")
        print(f"     (server {cfg['alerts']['ntfy_server']}; keep the topic private, anyone who knows it can read it)")
        print("  3. Run: python scripts/ndt.py alerts --test")
        return
    channels = notify.configured(cfg)
    if not channels:
        print("No alerts set up. Run: python scripts/ndt.py alerts --setup")
        return
    if args.test:
        for channel, ok, err in notify.send(cfg, "NSE Day Trader test", "Alerts work. Tickets will arrive here.",
                                            tags="white_check_mark"):
            print(f"  {channel}: {'sent' if ok else 'FAILED: ' + err}")
        return
    print(f"Alerts on: {', '.join(channels)}.")


def cmd_forward(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    now = pd.Timestamp.now(tz=IST)
    if not any(forward.eligible(forward.load_gate(ws, suite)) for suite in ("5m", "1h")):
        print("No setup may get tickets (nothing is TRADABLE or PROMISING), so there is nothing to forward-test. "
              "The weekly backtest decides when that changes.")
        forward.drift(ws, cfg, now)
        return
    if args.date:
        days = [pd.Timestamp(args.date).date()]
    elif args.backfill:
        days = forward.pending_days(ws, now)
        if not days:
            print("Nothing to backfill: no setup may get tickets, or no session has finished since the backtest.")
    else:
        days = [forward.default_day(now)]
    if days:
        print(f"Forward test: running the locked-in setups on {len(days)} session(s) "
              f"({days[0]}{' to ' + str(days[-1]) if len(days) > 1 else ''}).")
    for day in days:
        forward.run_day(ws, cfg, day, now=now)
    d = forward.drift(ws, cfg, now)
    lines = forward.describe(d)
    print("\nDrift kill switch (forward results vs the backtest):")
    print("\n".join(lines) if lines else "  No setup may get tickets, so there is nothing to forward-test.")
    for key, old, new in d["changes"]:
        if new == "suspended":
            print(f"SUSPENDED: {key}. Its tickets will show BLOCK until forward results recover.")
        elif old == "suspended":
            print(f"Lifted: {key} is back within the backtest's normal range.")


def cmd_autopilot(args) -> None:
    ws = _ws(args)
    autopilot.run(ws)


def cmd_schedule(args) -> None:
    ws = _ws(args)
    if args.install:
        print(schedule.install(ws.root))
    elif args.remove:
        print(schedule.remove(ws.root))
    else:
        print(schedule.describe(ws.root))
        print("\nRun with --install to set it up, --remove to undo.")


def cmd_dashboard(args) -> None:
    ws = _ws(args)
    cfg = load_config(ws)
    prices = {}
    for sym in universe.resolve(cfg, ws, log=lambda m: None):
        frame = data.load_cached(dataset.history_folder(ws, cfg), sym)
        if frame is not None and not frame.empty:
            prices[sym] = float(frame["close"].iloc[-1])
    path = dashboard.write(ws, cfg, prices=prices or None)
    print(f"Dashboard: {path}")


def main(argv: list[str] | None = None) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover
        pass
    p = argparse.ArgumentParser(prog="ndt", description="Proof-first NSE intraday research and paper trading. Places no orders.")
    p.add_argument("--workspace", default=None, help="folder for config, data and journal (default ./ndt_workspace or $NDT_HOME)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create or update config.json")
    s.add_argument("--capital", type=float)
    s.add_argument("--broker", choices=sorted(list(PRESETS) + ["custom"]))
    s.add_argument("--leverage", type=float)
    s.add_argument("--risk", type=float, help="risk per trade, %% of capital")
    s.add_argument("--mode", choices=["paper", "live"])
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("costs", help="round-trip costs, break-even moves and auto square-off times by broker")
    s.add_argument("--size", type=float, nargs="*", help="trade values in rupees")
    s.set_defaults(func=cmd_costs)

    s = sub.add_parser("fetch", help="bring price history up to date (Upstox: ~5 years of 5-minute bars), "
                                     "the NIFTY 50 index and the results calendar")
    s.add_argument("--source", choices=["upstox", "yahoo"], help="override data_source for this run")
    s.add_argument("--refresh-universe", action="store_true")
    s.add_argument("--refresh-events", action="store_true", help="re-download the results calendar now")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("backtest", help="walk-forward test every setup and update the gate")
    s.add_argument("--suite", choices=["5m", "1h", "all"], default="all")
    s.add_argument("--save-trades", action="store_true", help="also write every simulated trade to CSV")
    s.set_defaults(func=cmd_backtest)

    s = sub.add_parser("scan", help="look for signals on the latest completed bar")
    s.add_argument("--watch", action="store_true", help="re-scan after every bar until the entry window ends")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("ticket", help="show a trade ticket with risk checks")
    s.add_argument("id", type=int)
    s.add_argument("--take", action="store_true", help="record the trade in the journal")
    s.add_argument("--fill", type=float, help="your actual entry price (live trades)")
    s.add_argument("--seen", type=float, help="paper: the price your broker app shows right now (price check)")
    s.add_argument("--force", action="store_true", help="log a trade you took despite a BLOCK (marked as a rule break)")
    s.set_defaults(func=cmd_ticket)

    s = sub.add_parser("seen", help="record the broker-app price for a paper trade's entry or exit (price check)")
    s.add_argument("id", type=int)
    s.add_argument("--entry", type=float)
    s.add_argument("--exit", type=float)
    s.set_defaults(func=cmd_seen)

    s = sub.add_parser("pricecheck", help="compare your recorded broker prices with the model's fills")
    s.set_defaults(func=cmd_pricecheck)

    s = sub.add_parser("plan", help="capital planner: costs vs risk by account size and broker")
    s.add_argument("--capital", type=int, nargs="*", help="account sizes in rupees")
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("alerts", help="phone alerts (ntfy, free): --setup, --test, --off")
    s.add_argument("--setup", action="store_true", help="create a private ntfy topic and show how to subscribe")
    s.add_argument("--topic", help="use this ntfy topic")
    s.add_argument("--test", action="store_true", help="send a test alert")
    s.add_argument("--off", action="store_true", help="switch alerts off")
    s.set_defaults(func=cmd_alerts)

    s = sub.add_parser("forward", help="forward test: run the locked-in setups on finished sessions, then the drift check")
    s.add_argument("--date", help="one session, YYYY-MM-DD (default: the latest finished session)")
    s.add_argument("--backfill", action="store_true", help="every session since the backtest's last day")
    s.set_defaults(func=cmd_forward)

    s = sub.add_parser("autopilot", help="run today's routine: fetch, scan with alerts, settle, forward test, "
                                         "dashboard, evening fetch")
    s.set_defaults(func=cmd_autopilot)

    s = sub.add_parser("schedule", help="start the autopilot automatically every market day (Task Scheduler / cron)")
    s.add_argument("--install", action="store_true")
    s.add_argument("--remove", action="store_true")
    s.set_defaults(func=cmd_schedule)

    s = sub.add_parser("dashboard", help="write dashboard.html: verdicts, halts, paper results, readiness")
    s.set_defaults(func=cmd_dashboard)

    s = sub.add_parser("close", help="log the exit of a live trade")
    s.add_argument("id", type=int)
    s.add_argument("--exit", type=float, required=True)
    s.add_argument("--reason", default="manual", choices=["stop", "target", "manual", "square_off"])
    s.set_defaults(func=cmd_close)

    s = sub.add_parser("settle", help="settle open paper trades from real prices")
    s.set_defaults(func=cmd_settle)

    s = sub.add_parser("status", help="today's trades, limits, halts and running results")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("halt", help="kill switch: stop all new tickets now")
    s.add_argument("--reason", default="manual halt")
    s.add_argument("--days", type=int, help="lift automatically after this many days")
    s.set_defaults(func=cmd_halt)

    s = sub.add_parser("resume", help="lift your own halt (automatic halts lift on their own)")
    s.set_defaults(func=cmd_resume)

    s = sub.add_parser("readiness", help="check whether paper results allow live trading")
    s.set_defaults(func=cmd_readiness)

    s = sub.add_parser("import-csv", help="add your own bars for a symbol")
    s.add_argument("file")
    s.add_argument("--symbol", required=True)
    s.add_argument("--interval", choices=["5m", "1h"], default="5m")
    s.set_defaults(func=cmd_import)

    args = p.parse_args(argv)
    try:
        args.func(args)
    except ValueError as exc:
        raise SystemExit(str(exc))
