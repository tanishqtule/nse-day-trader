"""A one-page local dashboard (dashboard.html in your workspace): today's signals, halts, verdicts,
the forward test and drift kill switch, paper results, progress toward live trading, the price
check and the capital planner. Open it in any browser; it reloads itself every minute. It is
rebuilt by `dashboard`, after every scan in `scan --watch`, and by the autopilot after each session."""
from __future__ import annotations

import html
import json
import math

import numpy as np
import pandas as pd

from . import armour, forward, journal, planner
from .config import Workspace
from .data import IST
from .priority import LABELS as RULE_LABELS
from .report import LABEL, ORDER, SUITE_NAME, failed_checks

esc = html.escape


def _rs(x) -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "n/a"
    return ("-" if x < 0 else "") + f"Rs {abs(x):,.2f}"


def _line_chart(values: list[float], labels: list[str], width: int = 640, height: int = 200) -> str:
    if len(values) < 2:
        return '<p class="muted">The chart appears after two days of closed paper trades.</p>'
    ys = np.asarray(values, dtype=float)
    lo, hi = float(min(ys.min(), 0.0)), float(max(ys.max(), 0.0))
    if hi - lo < 1e-9:
        hi = lo + 1.0
    left, right, top, bottom = 56, 8, 10, height - 26
    xs = np.linspace(left, width - right, len(ys))

    def y(v):
        return top + (hi - v) / (hi - lo) * (bottom - top)
    pts = " ".join(f"{a:.1f},{y(v):.1f}" for a, v in zip(xs, ys))
    color = "var(--good)" if ys[-1] >= 0 else "var(--bad)"
    marks = sorted({round(hi, 2), 0.0, round(lo, 2)}, reverse=True)
    ticks = "".join(f'<text x="{left - 6}" y="{y(v) + 4:.1f}" text-anchor="end" class="tick">{esc(_rs(v).replace("Rs ", ""))}</text>'
                    for v in marks)
    return (f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" aria-label="cumulative paper result in rupees">'
            f'<line x1="{left}" x2="{width - right}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="zero"/>{ticks}'
            f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.5"/>'
            f'<text x="{left}" y="{height - 6}" class="tick">{esc(labels[0])}</text>'
            f'<text x="{width - right}" y="{height - 6}" text-anchor="end" class="tick">{esc(labels[-1])}</text></svg>')


def _progress(label: str, have: float, need: float, ok: bool | None = None) -> str:
    share = 0.0 if need <= 0 else max(0.0, min(1.0, have / need))
    done = ok if ok is not None else have >= need
    return (f'<div class="prog"><div class="prog-top"><span>{esc(label)}</span><span class="num">{have:g} / {need:g}</span></div>'
            f'<div class="bar"><div class="fill {"ok" if done else ""}" style="width:{share * 100:.0f}%"></div></div></div>')


def _gate_rows(ws: Workspace) -> str:
    rows = []
    for suite in ("5m", "1h"):
        path = ws.gate_path_for(suite)
        if not path.exists():
            continue
        with open(path, encoding="utf-8") as fh:
            gate = json.load(fh)
        meta = gate.get("meta", {})
        rows.append(f'<tr class="group"><td colspan="5">{esc(SUITE_NAME.get(suite, suite))} · {meta.get("days", "?")} days '
                    f'({esc(str(meta.get("first_day", "")))} to {esc(str(meta.get("last_day", "")))}) · '
                    f'tested {esc(gate.get("generated_at", ""))}</td></tr>')
        for fs, r in sorted(gate["results"].items(), key=lambda kv: ORDER.index(kv[1]["verdict"])):
            s = r.get("summary", {})
            acct = r.get("account", {})
            avg = f"{s['mean_r']:+.2f}R" if s.get("n") else "–"
            acc = _rs(acct.get("total_pnl_rs")) if s.get("n") else "–"
            rule = RULE_LABELS.get(r.get("current_rule") or "", "") if r["verdict"] in ("TRADABLE", "PROMISING") else ""
            notes = [rule] if rule else []
            if r["verdict"] in ("TRADABLE", "PROMISING"):
                le = ((r.get("realism") or {}).get("late_entry") or {}).get("by_delay", {})
                if le:
                    worst = le[max(le, key=int)]
                    notes.append(f"{max(le, key=int)} min late: {worst['adjusted_mean_r']:+.2f}R a trade")
                notes += [f"failed: {x}" for x in failed_checks(r)]
            note_html = "".join(f"<div class=muted>{esc(n)}</div>" for n in notes)
            rows.append(f'<tr><td>{esc(LABEL.get(fs, fs))}{note_html}</td>'
                        f'<td><span class="chip {r["verdict"].lower()}">{esc(r["verdict"].replace("_", " "))}</span></td>'
                        f'<td class="num">{s.get("n", 0)}</td><td class="num">{avg}</td><td class="num">{acc}</td></tr>')
    if not rows:
        return '<p class="muted">No gate results yet: run fetch, then backtest.</p>'
    return ('<div class="scroll"><table><thead><tr><th>Setup</th><th>Verdict</th><th class="num">Unseen trades</th>'
            '<th class="num">Avg after costs</th><th class="num">Your account</th></tr></thead><tbody>' +
            "".join(rows) + "</tbody></table></div>")


def _forward_card(ws: Workspace, cfg: dict) -> str:
    d = forward.load_drift(ws)
    setups = d.get("setups", {})
    fc = cfg.get("forward", {})
    rule = (f"After {fc.get('min_trades', 20)} trades over {fc.get('min_days', 10)} days, a setup is suspended if "
            f"results this bad would happen less than {float(fc.get('suspend_p', 0.05)):.0%} of the time in its backtest. "
            "It lifts on its own when later results recover.")
    if not setups:
        return ('<section class="card"><h2>Forward test</h2><p class="muted">Starts after the first finished session '
                f'once a setup may get tickets. {esc(rule)}</p></section>')
    rows = []
    for key, x in sorted(setups.items()):
        status = x["status"]
        cls = {"suspended": "rejected", "warning": "promising", "ok": "tradable"}.get(status, "insufficient_data")
        fwd = f"{x['forward_mean_r']:+.2f}R" if x.get("forward_mean_r") is not None else "–"
        rows.append(f'<tr><td>{esc(x.get("label", key))}</td><td><span class="chip {cls}">{esc(status.upper())}</span></td>'
                    f'<td class="num">{x["forward_trades"]} ({x["forward_days"]} d)</td><td class="num">{fwd}</td>'
                    f'<td class="num">{x["backtest_mean_r"]:+.2f}R</td><td class="num">{_rs(x.get("account_pnl_rs"))}</td></tr>')
    fwd = forward.load(ws)
    taken = fwd[fwd["taken"]] if len(fwd) else fwd
    by_day = taken.groupby("date")["pnl_net"].sum().sort_index() if len(taken) else pd.Series(dtype=float)
    chart = _line_chart(list(by_day.cumsum()), list(by_day.index)) if len(by_day) >= 2 else ""
    return ('<section class="card"><h2>Forward test and drift kill switch</h2>'
            '<p class="muted">Every finished session, the locked-in setups are run on that day\'s bars. '
            'Your account column takes only what your daily limits allow.</p>'
            '<div class="scroll"><table><thead><tr><th>Setup</th><th>Status</th><th class="num">Forward trades</th>'
            '<th class="num">Forward avg</th><th class="num">Backtest avg</th><th class="num">Your account</th></tr></thead><tbody>'
            + "".join(rows) + f'</tbody></table></div>{chart}<p class="muted">{esc(rule)}</p></section>')


def build(ws: Workspace, cfg: dict, now: pd.Timestamp | None = None, prices: dict | None = None) -> str:
    now = now or pd.Timestamp.now(tz=IST)
    df = journal.load(ws)
    st = armour.state(ws, cfg, df, now)
    halt_lines = armour.describe(st)
    day = journal.day_state(df, str(now.date()))
    paper = df[(df["mode"] == "paper") & (df["status"] == "closed")]
    live = df[(df["mode"] == "live") & (df["status"] == "closed")]
    need_n = int(cfg["readiness"]["min_paper_trades"])
    need_days = int(cfg["readiness"]["min_paper_days"])
    pc = journal.price_check(ws, cfg, now, log=lambda m: None)
    by_day = paper.groupby("date")["pnl_net"].sum().sort_index() if len(paper) else pd.Series(dtype=float)
    chart = _line_chart(list(by_day.cumsum()), list(by_day.index))
    stats = ""
    if len(paper):
        wins = (paper["pnl_net"] > 0).mean() * 100
        stats = (f'<div class="kpis"><div><span class="k">Paper trades</span><span class="v">{len(paper)}</span></div>'
                 f'<div><span class="k">After costs</span><span class="v {"good" if paper["pnl_net"].sum() >= 0 else "bad"}">'
                 f'{_rs(paper["pnl_net"].sum())}</span></div>'
                 f'<div><span class="k">Average</span><span class="v">{paper["r_net"].mean():+.2f}R</span></div>'
                 f'<div><span class="k">Win rate</span><span class="v">{wins:.0f}%</span></div></div>')
    recent = df[df["status"].isin(("closed", "open", "pending"))].tail(15).iloc[::-1]
    trade_rows = "".join(
        f'<tr><td>{esc(str(r["date"]))}</td><td>{esc(str(r["symbol"]))}</td><td>{esc(str(r["side"]))}</td>'
        f'<td>{esc(str(r["mode"]))}</td><td>{esc(str(r["status"]))}</td>'
        f'<td class="num">{_rs(r["pnl_net"]) if r["status"] == "closed" else "–"}</td></tr>' for _, r in recent.iterrows())
    cands = []
    if ws.candidates_path.exists():
        with open(ws.candidates_path, encoding="utf-8") as fh:
            payload = json.load(fh)
        for c in payload.get("candidates", []):
            how = f"stop {c['trigger']:.2f}" if c.get("entry_mode") == "stop" else f"~{c['est_entry']:.2f}"
            cands.append(f"<li><b>#{c['id']} {esc(c['symbol'])}</b> {esc(c['side'])} {esc(how)}, stop {c['stop']:.2f} "
                         f"<span class='muted'>({esc(c['label'])}, {esc(payload.get('scanned_at', '')[11:16])})</span></li>")
    plan = planner.table(cfg, capitals=sorted({int(cfg["capital"]), 5000, 10000, 25000}), prices=prices)
    by = {(r["capital"], r["broker"], r["stop"]): r for r in plan["rows"]}
    plan_rows = "".join(
        f'<tr><td class="num">Rs {c:,}</td>' + "".join(
            f'<td class="num {"good" if by[(c, b, 0.01)]["cost_r"] <= plan["cap"] else "bad"}">{by[(c, b, 0.01)]["cost_r"]:.2f}x</td>'
            for b in plan["brokers"]) + "</tr>" for c in plan["capitals"])
    pc_text = (f"{pc['n']} recorded price(s). " +
               (f"Median {pc['median_bps']:+.1f} bp against the model's reference price (the model allows "
                f"{pc['model_bps']:.0f} bp)." if pc["n"] else "Record the price your broker app shows when you take a paper ticket.") +
               (f" Suggestion: set slippage_bps to {pc['suggested_slippage_bps']:.0f} and re-run the backtest."
                if pc.get("suggested_slippage_bps") else ""))
    status = ("<ul class='alerts'>" + "".join(f"<li>{esc(line)}</li>" for line in halt_lines) + "</ul>") if halt_lines \
        else '<p class="good">No halts. No cool-down.</p>'
    style = """
:root{--bg:#f4f5f7;--card:#fff;--ink:#16202c;--muted:#5d6878;--line:#dde1e7;--accent:#0f5f73;--good:#1b7a4a;--bad:#b4291f;--warn:#9b5a00}
@media (prefers-color-scheme:dark){:root{--bg:#10151c;--card:#18202a;--ink:#e6eaf0;--muted:#9aa3b2;--line:#2b3442;--accent:#5cb8cc;--good:#5cc48c;--bad:#f08a80;--warn:#e6b35a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:920px;margin:0 auto;padding:20px 16px 48px;display:grid;gap:16px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:0 0 10px}.muted{color:var(--muted)}.good{color:var(--good)}.bad{color:var(--bad)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;min-width:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500}.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr.group td{color:var(--muted);font-size:12.5px;padding-top:14px}.scroll{overflow-x:auto}
.chip{font-size:11px;font-weight:700;letter-spacing:.04em;padding:3px 7px;border-radius:4px;white-space:nowrap}
.tradable{color:var(--good);background:color-mix(in srgb,var(--good) 14%,transparent)}
.promising{color:var(--warn);background:color-mix(in srgb,var(--warn) 14%,transparent)}
.rejected,.blocked_by_costs{color:var(--bad);background:color-mix(in srgb,var(--bad) 12%,transparent)}
.insufficient_data{color:var(--muted);background:color-mix(in srgb,var(--muted) 14%,transparent)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin-bottom:10px}
.kpis div{border-top:2px solid var(--line);padding-top:6px;display:grid}.k{font-size:12.5px;color:var(--muted)}.v{font-size:19px;font-variant-numeric:tabular-nums}
.chart{width:100%;height:auto}.zero{stroke:var(--line)}.tick{fill:var(--muted);font-size:11px}
.prog{margin:8px 0}.prog-top{display:flex;justify-content:space-between;font-size:14px}.bar{height:8px;background:var(--line);border-radius:4px;overflow:hidden}
.fill{height:100%;background:var(--accent)}.fill.ok{background:var(--good)}ul{margin:0;padding-left:18px}.alerts li{color:var(--bad)}
"""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60"><title>NSE Day Trader</title><style>{style}</style></head><body><main>
<header><h1>NSE Day Trader</h1><p class="muted">Updated {esc(now.strftime('%d %b %Y, %H:%M IST'))} · {esc(cfg['mode'])} mode ·
Rs {cfg['capital']:,.0f} with {esc(str(cfg['broker']))} · {esc(cfg.get('data_source', 'upstox'))} data · places no orders</p></header>
<section class="grid">
 <div class="card"><h2>Right now</h2>{status}
  <p>Today: {day['trades']} of {cfg['max_trades_per_day']} trades, realized {_rs(day['realized'])}.</p></div>
 <div class="card"><h2>Ready for live?</h2>
  {_progress('Closed paper trades', len(paper), need_n)}
  {_progress('Trading days', int(paper['date'].nunique()) if len(paper) else 0, need_days)}
  {_progress('Recorded broker prices', pc['n'], pc['need'], pc['ok'])}
  <p class="muted">Live mode also needs a TRADABLE setup, a positive paper result and no rule breaks (run readiness).</p></div>
</section>
<section class="card"><h2>Gate verdicts</h2>{_gate_rows(ws)}
<p class="muted">Only TRADABLE setups may trade real money. PROMISING is paper only.</p></section>
{_forward_card(ws, cfg)}
<section class="card"><h2>Paper results</h2>{stats}{chart}
{('<p class="muted">Live trades so far: ' + str(len(live)) + ', ' + _rs(live['pnl_net'].sum()) + '.</p>') if len(live) else ''}</section>
<section class="grid">
 <div class="card"><h2>Price check</h2><p>{esc(pc_text)}</p></div>
 <div class="card"><h2>Latest scan</h2>{('<ul>' + ''.join(cands) + '</ul>') if cands else '<p class="muted">No open candidates.</p>'}</div>
</section>
<section class="card"><h2>Costs vs risk by account size</h2><p class="muted">Cost of one trade as a share of the money at
risk, stop 1% away, {cfg['risk_per_trade_pct']}% risk. Your cap: {plan['cap']:.2f}x.</p>
<div class="scroll"><table><thead><tr><th class="num">Capital</th>{''.join(f'<th class="num">{esc(b.title())}</th>' for b in plan['brokers'])}</tr></thead>
<tbody>{plan_rows}</tbody></table></div></section>
<section class="card"><h2>Recent trades</h2>{('<div class="scroll"><table><thead><tr><th>Date</th><th>Stock</th><th>Side</th><th>Mode</th><th>Status</th><th class="num">Result</th></tr></thead><tbody>' + trade_rows + '</tbody></table></div>') if trade_rows else '<p class="muted">No trades yet.</p>'}</section>
<p class="muted">Research tool, not investment advice. Past results, even on unseen data, do not predict the future.</p>
</main></body></html>"""


def write(ws: Workspace, cfg: dict, now: pd.Timestamp | None = None, prices: dict | None = None):
    ws.ensure()
    ws.dashboard_path.write_text(build(ws, cfg, now, prices), encoding="utf-8")
    return ws.dashboard_path
