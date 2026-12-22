"""Write the edge-gate results as gate.json (for the tools), Markdown (for Claude) and HTML (for you)."""
from __future__ import annotations

import datetime as dt
import html
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from .costs import PRESETS, fees_from_config, round_trip
from .setups import DESCRIPTIONS
from .validate import BLOCKED, INSUFFICIENT, PROMISING, REJECTED, TRADABLE, VERDICT_TEXT

ORDER = [TRADABLE, PROMISING, INSUFFICIENT, REJECTED, BLOCKED]
LABEL = {
    "orb_long": "Opening-range breakout, long", "orb_short": "Opening-range breakout, short",
    "vwap_pullback_long": "VWAP pullback, long", "vwap_pullback_short": "VWAP pullback, short",
    "prevday_breakout_long": "Previous-day high breakout, long",
    "prevday_breakout_short": "Previous-day low breakdown, short",
    "stocks_in_play_long": "Stocks in play, long", "stocks_in_play_short": "Stocks in play, short",
    "orb60_long": "First-hour breakout, long (hourly)", "orb60_short": "First-hour breakout, short (hourly)",
    "fh_momentum_long": "First-hour momentum, long (hourly)", "fh_momentum_short": "First-hour momentum, short (hourly)",
}
SUITE_NAME = {"5m": "5-minute suite", "1h": "hourly suite"}
SUITE_DEPTH = {"5m": "5-minute bars: Upstox history starts in January 2022; Yahoo keeps about 60 days unless you keep fetching.",
               "1h": "Hourly bars are coarse: stops and targets inside one hour are resolved pessimistically."}


def _rule_line(r: dict) -> str | None:
    acct = r.get("account", {})
    if "first_come_pnl_rs" not in acct:
        return None
    used = acct.get("rules_used") or {}
    mix = ", ".join(f"{RULE_TEXT.get(k, k)} {v}x" for k, v in sorted(used.items(), key=lambda kv: -kv[1]))
    return (f"Signal priority picked on each training window ({mix or 'none'}): account {_rs(acct['total_pnl_rs'])} "
            f"vs {_rs(acct['first_come_pnl_rs'])} taking the first signals. Rule now: "
            f"{RULE_TEXT.get(r.get('current_rule') or 'first', r.get('current_rule'))}.")


CHECK_TEXT = {
    "enough_trades": "enough out-of-sample trades",
    "positive_after_costs": "positive after costs",
    "significant": "statistically above zero (day-block bootstrap, corrected for the number of setups tested)",
    "profit_factor": "profit factor at least 1.10",
    "consistent_across_windows": "profitable in most test windows",
    "survives_cost_stress": "still positive with 1.5x costs and 2x slippage",
    "selection_holds_up": "the best in-sample parameters rarely lose on unseen data (CSCV probability of loss within the limit)",
    "account_makes_money": "your account (max trades a day, loss limits, cash) made money on the unseen days",
    "not_few_lucky_days": "still profitable without its 3 best days",
    "survives_late_entry": "still profitable when you enter 2 minutes late (tested on 1-minute bars)",
}
RULE_TEXT = {
    "first": "first signals of the day",
    "in_play": "stocks in play only",
    "with_market": "with the market only",
    "in_play_with_market": "stocks in play, with the market",
}


def verdict_text(r: dict) -> str:
    if r["verdict"] == REJECTED and not r.get("summary", {}).get("n"):
        return "Never qualified: no parameter choice made money after costs in any training window. Do not trade it."
    if r["verdict"] == BLOCKED:
        return VERDICT_TEXT[BLOCKED]
    return VERDICT_TEXT.get(r["verdict"], "")


def failed_checks(r: dict) -> list[str]:
    out = []
    for k, ok in r.get("checks", {}).items():
        if ok is None:
            why = ((r.get("realism") or {}).get("late_entry") or {}).get("skipped_reason", "it could not run")
            out.append(f"{CHECK_TEXT.get(k, k)}: not tested, {why}")
        elif not ok:
            out.append(CHECK_TEXT.get(k, k))
    return out


def realism_lines(r: dict) -> list[str]:
    """Plain-language results of the tests that match how you trade (realism.py)."""
    real = r.get("realism") or {}
    out = []
    lk = real.get("lucky_days") or {}
    if lk.get("best_days"):
        acct = real.get("account_lucky_days") or {}
        text = (f"Few lucky days: the {lk['k']} best days made {lk['best_days_r']:+.1f}R of the {lk['total_r']:+.1f}R "
                f"total; without them {_num(lk.get('mean_r_without'))}R per trade over {lk['trades_without']} trades")
        if acct:
            text += f"; your account without its {acct['k']} best days: {_rs(acct['total_rs_without'])}"
        out.append(text + ".")
    le = real.get("late_entry") or {}
    if le.get("by_delay"):
        parts = []
        for d, row in sorted(le["by_delay"].items(), key=lambda kv: int(kv[0])):
            parts.append(f"{d} min late changes each trade by {row['cost_r']:+.2f}R, leaving about "
                         f"{row['adjusted_mean_r']:+.2f}R a trade ({row['skipped']} of {le['tested']} trades skipped "
                         f"because the price had already passed the stop or target)")
        out.append(f"Late entry ({le['tested']} trades re-run on 1-minute bars, on time {le['on_time_1m_mean_r']:+.2f}R): "
                   + "; ".join(parts) + ".")
    elif le.get("skipped_reason"):
        out.append(f"Late entry: not tested, {le['skipped_reason']}.")
    rg = real.get("regimes") or {}
    if rg.get("up") and rg.get("down"):
        out.append(f"NIFTY 50 up days: {rg['up']['trades']} trades, {_num(rg['up']['mean_r'])}R each; down days: "
                   f"{rg['down']['trades']} trades, {_num(rg['down']['mean_r'])}R each. It {rg.get('note', '')}.")
    sl = real.get("slippage") or {}
    if sl.get("breakeven_bps") is not None:
        out.append(f"Slippage limit: the average trade breaks even at about {sl['breakeven_bps']:.0f} basis points "
                   f"per fill ({sl['breakeven_bps'] / 100:.2f}%); the test assumes {sl['model_bps']:.0f}.")
    elif sl.get("already_losing"):
        out.append("Slippage limit: none, it already loses at the assumed slippage.")
    return out


def _rs(x: float) -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "n/a"
    sign = "-" if x < 0 else ""
    return f"{sign}Rs {abs(x):,.2f}" if abs(x) < 100 else f"{sign}Rs {abs(x):,.0f}"


def _num(x, fmt="{:+.2f}") -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "n/a"
    return fmt.format(x)


def cost_snapshot(cfg: dict, trade_value: float) -> dict:
    out = {}
    for key, fees in list(PRESETS.items()):
        c = round_trip(trade_value, trade_value, 1, "long", fees)
        out[key] = {"total": c["total"], "pct": c["total"] / trade_value * 100}
    mine = fees_from_config(cfg)
    c = round_trip(trade_value, trade_value, 1, "long", mine)
    out["yours"] = {"broker": mine.name, "total": c["total"], "pct": c["total"] / trade_value * 100}
    return out


def build_payload(results: dict, cfg: dict, meta: dict) -> dict:
    gated = {}
    for fs, r in results.items():
        if fs == "random_baseline":
            continue
        r2 = {k: v for k, v in r.items() if k != "oos_trades"}
        r2["label"] = LABEL.get(fs, fs)
        r2["what"] = DESCRIPTIONS.get(fs.rsplit("_", 1)[0], "")
        gated[fs] = r2
    return {
        "generated_at": pd.Timestamp.now(tz="Asia/Kolkata").strftime("%Y-%m-%d %H:%M IST"),
        "meta": meta,
        "config": {k: cfg[k] for k in ("capital", "broker", "leverage", "risk_per_trade_pct",
                                       "max_trades_per_day", "daily_loss_limit_pct",
                                       "max_consecutive_losses", "max_cost_to_risk", "slippage_bps",
                                       "square_off_time", "universe", "mode")}
                  | {"train_days": (cfg["walk_forward"] if meta.get("suite", "5m") == "5m" else cfg["hourly"]["walk_forward"])["train_days"],
                     "test_days": (cfg["walk_forward"] if meta.get("suite", "5m") == "5m" else cfg["hourly"]["walk_forward"])["test_days"],
                     "armour": cfg.get("armour", {}), "max_selection_loss": cfg["gate"].get("max_selection_loss", 0.25)},
        "results": gated,
        "baseline": results.get("random_baseline", {}),
    }


def save_gate(path: Path, payload: dict) -> None:
    def default(o):
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, (dt.date, pd.Timestamp)):
            return str(o)
        raise TypeError(type(o))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=1, default=default)


def console_summary(payload: dict) -> str:
    m, c = payload["meta"], payload["config"]
    lines = [
        f"== {SUITE_NAME.get(m.get('suite', '5m'), '')} ==",
        f"Data: {m['symbols']} stocks, {m['days']} trading days ({m['first_day']} to {m['last_day']}).",
        f"Account: Rs {c['capital']:,.0f} on {c['broker']} at {c['leverage']}x, risking {c['risk_per_trade_pct']}% per trade.",
        f"Simulated trades: {m['trades']:,}. Skipped: {m['skipped_text']}.",
        "",
        f"{'Setup':38} {'Verdict':18} {'OOS trades':>10} {'Avg R after costs':>18} {'Your account':>14} {'PBO':>5}",
    ]
    if m.get("data_source"):
        lines.insert(2, f"Prices: {m['data_source']}" + ("; NIFTY 50 members as of each day." if m.get("point_in_time") else "."))
    for fs, r in sorted(payload["results"].items(), key=lambda kv: ORDER.index(kv[1]["verdict"])):
        s = r["summary"]
        acct = r.get("account", {})
        pbo = (r.get("pbo") or {}).get("pbo")
        lines.append(
            f"{r['label']:38} {r['verdict']:18} {s.get('n', 0):>10} "
            f"{_num(s.get('mean_r')) if s.get('n') else '-':>18} "
            f"{_rs(acct.get('total_pnl_rs', 0)) if s.get('n') else '-':>14} "
            f"{_num(pbo, '{:.2f}') if pbo is not None else '-':>5}"
        )
    ratios = [r["median_cost_to_risk"] for r in payload["results"].values() if r.get("median_cost_to_risk")]
    if ratios:
        lines += ["", f"Blocked by costs: on a typical signal, round-trip costs were about {np.median(ratios):.1f}x "
                      f"the money at risk. `costs` shows which broker or trade size changes that."]
    b = payload.get("baseline", {}).get("summary", {})
    if b.get("n"):
        lines += ["", f"Coin-flip baseline: {b['n']} trades, {b['mean_r_gross']:+.2f}R before costs, "
                      f"{b['mean_r']:+.2f}R after costs. That gap is what costs alone take."]
    allowed = [r["label"] for r in payload["results"].values() if r["verdict"] in (TRADABLE, PROMISING)]
    for r in payload["results"].values():
        if r["verdict"] in (TRADABLE, PROMISING):
            lines += ["", f"{r['label']}:"] + [f"  - {x}" for x in realism_lines(r)]
            failed = failed_checks(r)
            if failed:
                lines.append("  - Failed checks: " + "; ".join(failed))
    lines += ["", ("Paper-trade candidates: " + ", ".join(allowed)) if allowed else
              "Nothing passed. The right move is not to trade these setups at these settings."]
    return "\n".join(lines)


# ---- Markdown -----------------------------------------------------------------------------

def markdown_report(payload: dict) -> str:
    m, c = payload["meta"], payload["config"]
    out = [
        f"# Edge gate report: {SUITE_NAME.get(m.get('suite', '5m'), '')}",
        "",
        f"Generated {payload['generated_at']}. Data: {m['symbols']} stocks, {m['days']} trading days "
        f"({m['first_day']} to {m['last_day']}), {m['trades']:,} simulated trades, "
        f"{m.get('data_source', 'yahoo')} prices" + (", NIFTY 50 members as of each day." if m.get("point_in_time") else "."),
        f"Account: Rs {c['capital']:,.0f}, broker {c['broker']}, leverage {c['leverage']}x, risk "
        f"{c['risk_per_trade_pct']}% per trade, max {c['max_trades_per_day']} trades/day, daily loss "
        f"limit {c['daily_loss_limit_pct']}%.",
        "",
        "## Costs at your typical trade size",
        "",
    ]
    snap = m.get("cost_snapshot", {})
    tv = m.get("typical_trade_value")
    if snap and tv:
        out.append(f"Typical trade value: Rs {tv:,.0f}. Round-trip cost and the move needed to break even:")
        out.append("")
        for key in PRESETS:
            out.append(f"- {PRESETS[key].name}: {_rs(snap[key]['total'])} ({snap[key]['pct']:.2f}%)")
        out.append("")
    out += ["## Verdicts", ""]
    for fs, r in sorted(payload["results"].items(), key=lambda kv: ORDER.index(kv[1]["verdict"])):
        s = r["summary"]
        out.append(f"### {r['label']}: {r['verdict']}")
        out.append("")
        out.append(verdict_text(r))
        if r.get("note") and r["verdict"] == BLOCKED:
            out.append(r["note"])
        if s.get("n"):
            acct = r["account"]
            mo = acct.get("month", {})
            out += [
                "",
                f"- Out-of-sample trades: {s['n']} over {s['days']} days; traded {r.get('windows_traded')} of "
                f"{r.get('windows_total')} test windows",
                f"- Average result per trade after costs: {s['mean_r']:+.2f}R (95% range "
                f"{r['ci95_mean_r'][0]:+.2f} to {r['ci95_mean_r'][1]:+.2f}); before costs {s['mean_r_gross']:+.2f}R",
                f"- Win rate {s['win_rate']*100:.0f}%, profit factor {_num(s['profit_factor'], '{:.2f}')}, "
                f"average cost {_rs(s['mean_cost_rs'])} = {s['mean_cost_r']:.2f}R",
                f"- With 1.5x costs and 2x slippage: {_num(r.get('stress_mean_r'))}R per trade",
                f"- Day-level t-statistic {_num(r.get('day_t'), '{:.2f}')} (finance research asks for t > 3 before believing a new edge)",
                f"- Overfitting test (CSCV): the in-sample winner lost on unseen data in "
                f"{_num((r.get('pbo') or {}).get('p_oos_loss'), '{:.0%}')} of splits; probability of backtest "
                f"overfitting {_num((r.get('pbo') or {}).get('pbo'), '{:.2f}')} (0.5 = parameter choice is a coin flip)",
                f"- Your account replay ({acct['trades_taken']} trades taken under your daily rules): "
                f"{_rs(acct['total_pnl_rs'])} total, worst day {_rs(acct['worst_day_rs'])}, "
                f"max drawdown {_rs(acct['max_drawdown_rs'])}",
            ]
            line = _rule_line(r)
            if line:
                out.append(f"- {line}")
            if mo:
                out.append(f"- A typical month from these days: median {_rs(mo['median'])}, 90% range "
                           f"{_rs(mo['p05'])} to {_rs(mo['p95'])}, chance of a losing month {mo['p_loss']*100:.0f}%")
            out += [f"- {line}" for line in realism_lines(r)]
            if r.get("checks"):
                failed = failed_checks(r)
                out.append(f"- Failed checks: {'; '.join(failed) if failed else 'none'}")
        if r.get("current_pick") and r["verdict"] in (TRADABLE, PROMISING):
            out.append(f"- Parameters to use now (re-picked on the latest {c.get('train_days', 30)} trading days): `{r['current_pick']}`")
        out.append("")
    b = payload.get("baseline", {}).get("summary", {})
    if b.get("n"):
        out += ["## Coin-flip baseline", "",
                f"{b['n']} random trades: {b['mean_r_gross']:+.2f}R per trade before costs, {b['mean_r']:+.2f}R after. "
                "A setup has to beat this by a clear margin to mean anything.", ""]
    skipped = m.get("skipped", {})
    armour_skips = {k: v for k, v in skipped.items() if k in ("results day", "market stress")}
    if armour_skips:
        out += ["## Armour", "", "Entries skipped by the armour rules in this test: " +
                ", ".join(f"{k} {v:,}" for k, v in armour_skips.items()) + ".", ""]
    out += ["## Limits of this test", "",
            f"- {SUITE_DEPTH.get(m.get('suite', '5m'), '')}",
            "- Free price feeds are unofficial and can contain gaps; demergers are not price-adjusted (gaps over 20% "
            "restart the look-back windows).",
            "- Fills are modelled, not real. Stops are assumed to fill first when a bar touches both levels.",
            "- Past results, even out-of-sample, do not guarantee future results.",
            ""]
    return "\n".join(out)


# ---- HTML ---------------------------------------------------------------------------------

def _spark(values: list[float], width: int = 520, height: int = 120, zero: bool = True) -> str:
    if len(values) < 2:
        return '<p class="muted">Not enough points to draw.</p>'
    ys = np.asarray(values, dtype=float)
    lo, hi = float(min(ys.min(), 0.0)), float(max(ys.max(), 0.0))
    if hi - lo < 1e-9:
        hi = lo + 1.0
    pad = 6
    xs = np.linspace(pad, width - pad, len(ys))
    def y(v):
        return pad + (hi - v) / (hi - lo) * (height - 2 * pad)
    pts = " ".join(f"{x:.1f},{y(v):.1f}" for x, v in zip(xs, ys))
    color = "var(--good)" if ys[-1] >= 0 else "var(--bad)"
    zero_line = (f'<line x1="{pad}" x2="{width - pad}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="zero"/>'
                 if zero else "")
    return (f'<svg viewBox="0 0 {width} {height}" class="spark" role="img" aria-label="cumulative result">'
            f'{zero_line}<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/></svg>')


def html_report(payload: dict, oos: dict[str, pd.DataFrame]) -> str:
    m, c = payload["meta"], payload["config"]
    esc = html.escape
    cards = []
    for fs, r in sorted(payload["results"].items(), key=lambda kv: ORDER.index(kv[1]["verdict"])):
        s = r["summary"]
        v = r["verdict"]
        body = [f'<p class="muted">{esc(r.get("what", ""))}</p>', f"<p>{esc(verdict_text(r))}</p>"]
        if r.get("note") and v == BLOCKED:
            body.append(f"<p>{esc(r['note'])}</p>")
        if s.get("n"):
            acct = r["account"]
            mo = acct.get("month", {})
            rows = [
                ("Out-of-sample trades", f"{s['n']} over {s['days']} days"),
                ("Test windows traded", f"{r.get('windows_traded')} of {r.get('windows_total')}"),
                ("Avg per trade after costs", f"{s['mean_r']:+.2f}R (95% range {r['ci95_mean_r'][0]:+.2f} to {r['ci95_mean_r'][1]:+.2f})"),
                ("Avg per trade before costs", f"{s['mean_r_gross']:+.2f}R"),
                ("Win rate / profit factor", f"{s['win_rate']*100:.0f}% / {_num(s['profit_factor'], '{:.2f}')}"),
                ("Average cost per trade", f"{_rs(s['mean_cost_rs'])} ({s['mean_cost_r']:.2f}R)"),
                ("With 1.5x costs, 2x slippage", f"{_num(r.get('stress_mean_r'))}R"),
                ("Day-level t-statistic", f"{_num(r.get('day_t'), '{:.2f}')} (research hurdle: 3)"),
                ("Best parameters lose on unseen halves", _num((r.get('pbo') or {}).get('p_oos_loss'), '{:.0%}')),
                ("Overfitting probability (PBO)", _num((r.get('pbo') or {}).get('pbo'), '{:.2f}')),
                ("Your account replay", f"{_rs(acct['total_pnl_rs'])} from {acct['trades_taken']} trades"),
                ("Taking the first signals instead", _rs(acct.get("first_come_pnl_rs"))),
                ("Signal priority now", RULE_TEXT.get(r.get("current_rule") or "first", "")),
                ("Worst day / max drawdown", f"{_rs(acct['worst_day_rs'])} / {_rs(acct['max_drawdown_rs'])}"),
            ]
            if mo:
                rows.append(("Typical month (median, 90% range)",
                             f"{_rs(mo['median'])} ({_rs(mo['p05'])} to {_rs(mo['p95'])})"))
                rows.append(("Chance of a losing month", f"{mo['p_loss']*100:.0f}%"))
            body.append("<table>" + "".join(f"<tr><th>{esc(a)}</th><td>{esc(b)}</td></tr>" for a, b in rows) + "</table>")
            tr = oos.get(fs)
            if tr is not None and not tr.empty:
                body.append("<h4>Cumulative R, every out-of-sample trade</h4>")
                body.append(_spark(list(tr["r_net"].cumsum())))
            daily = acct.get("daily", {})
            if daily:
                body.append("<h4>Your account, cumulative rupees by day</h4>")
                body.append(_spark(list(np.cumsum(list(daily.values())))))
            real = realism_lines(r)
            if real:
                body.append("<h4>Tests that match how you trade</h4><ul>" +
                            "".join(f"<li>{esc(x)}</li>" for x in real) + "</ul>")
            failed = failed_checks(r)
            if failed:
                body.append(f'<p class="muted">Failed checks: {esc("; ".join(failed))}</p>')
        if r.get("current_pick") and v in (TRADABLE, PROMISING):
            body.append(f'<p class="muted">Parameters to use now: <code>{esc(r["current_pick"])}</code></p>')
        cards.append(f'<section class="card"><h3>{esc(r["label"])} <span class="chip {v.lower()}">{esc(v)}</span></h3>{"".join(body)}</section>')

    snap = m.get("cost_snapshot", {})
    tv = m.get("typical_trade_value")
    cost_rows = ""
    if snap and tv:
        cost_rows = "".join(
            f"<tr><th>{esc(PRESETS[k].name)}</th><td>{_rs(snap[k]['total'])}</td><td>{snap[k]['pct']:.2f}%</td></tr>"
            for k in PRESETS)
    b = payload.get("baseline", {}).get("summary", {})
    baseline = ""
    if b.get("n"):
        baseline = (f"<p>Coin-flip baseline ({b['n']} random trades): <strong>{b['mean_r_gross']:+.2f}R</strong> before costs, "
                    f"<strong>{b['mean_r']:+.2f}R</strong> after. That gap is what costs and slippage take from a trade with no edge.</p>")
    style = """
:root{--bg:#f7f7f4;--fg:#1d1d1b;--muted:#6b6b66;--card:#ffffff;--line:#e3e2dc;--good:#1f7a4d;--bad:#b3261e;--warn:#9a6700;--grey:#6b6b66}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#151513;--fg:#ecebe6;--muted:#a3a29b;--card:#1f1f1c;--line:#34332f;--good:#5cc28f;--bad:#f2867e;--warn:#e0b44a;--grey:#a3a29b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px 48px}h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:28px 0 8px}
h3{font-size:17px;margin:0 0 6px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}h4{font-size:14px;margin:14px 0 4px;color:var(--muted);font-weight:600}
.muted{color:var(--muted)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:12px 0}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:500;color:var(--muted);width:45%}.chip{font-size:12px;padding:2px 8px;border-radius:99px;border:1px solid currentColor;font-weight:600}
.tradable{color:var(--good)}.promising{color:var(--warn)}.rejected,.blocked_by_costs{color:var(--bad)}.insufficient_data{color:var(--grey)}
.spark{width:100%;height:auto;display:block}.zero{stroke:var(--line);stroke-width:1}code{font-size:12px;word-break:break-all}
"""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Edge Gate Report</title><style>{style}</style></head><body><main>
<h1>Edge gate report: {esc(SUITE_NAME.get(m.get('suite', '5m'), ''))}</h1>
<p class="muted">Generated {esc(payload['generated_at'])}. {m['symbols']} stocks, {m['days']} trading days ({esc(str(m['first_day']))} to {esc(str(m['last_day']))}), {m['trades']:,} simulated trades, {esc(str(m.get('data_source', 'yahoo')))} prices{', NIFTY 50 members as of each day' if m.get('point_in_time') else ''}.</p>
<p>Account: Rs {c['capital']:,.0f} with {esc(str(c['broker']))}, leverage {c['leverage']}x, risking {c['risk_per_trade_pct']}% per trade, at most {c['max_trades_per_day']} trades a day, stop for the day at a {c['daily_loss_limit_pct']}% loss.</p>
<h2>What costs do at your size</h2>
<p>Typical trade value in this test: Rs {tv or 0:,.0f}. Buy-and-sell cost, and the price move needed just to break even:</p>
<table>{cost_rows}</table>
{baseline}
<h2>Verdicts</h2>
{''.join(cards)}
<h2>Limits of this test</h2>
<ul><li>{esc(SUITE_DEPTH.get(m.get('suite', '5m'), ''))}</li>
<li>Fills are modelled: entry at the next bar's open, stops assumed to fill first when a bar touches both levels.</li>
<li>Even out-of-sample results describe the past. Markets change; re-run this every week.</li></ul>
</main></body></html>"""
