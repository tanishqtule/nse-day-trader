"""Capital planner: what costs do to a trade at different account sizes and brokers.

For a trade that risks `risk_per_trade_pct` of capital with the stop a given distance away, the
position is the risk budget divided by the stop distance, capped by your buying power. Costs
are compared with the money at risk (the same cost-to-risk check every ticket passes). This is
arithmetic about costs, not a forecast of profit: a bigger account does not create an edge.
"""
from __future__ import annotations

from .costs import PRESETS, round_trip

STOPS = (0.005, 0.01, 0.015)
CAPITALS = (2000, 5000, 10000, 25000, 50000)


def trade_cost(capital: float, broker: str, stop: float, risk_pct: float = 1.0, leverage: float = 1.0) -> dict:
    fees = PRESETS[broker]
    risk_budget = capital * risk_pct / 100.0
    value = min(capital * leverage, risk_budget / stop)
    cost = round_trip(value, value, 1, "long", fees)["total"]
    at_risk = value * stop
    return {"capital": capital, "broker": broker, "stop": stop, "position": value, "cost": cost,
            "at_risk": at_risk, "cost_r": cost / at_risk if at_risk > 0 else float("inf")}


def minimum_capital(broker: str, stop: float, cap: float, risk_pct: float = 1.0, leverage: float = 1.0,
                    upto: int = 500_000, step: int = 500) -> int | None:
    """Smallest capital (in steps of Rs 500) from which this stop distance passes the cost cap at
    every larger size too. (STT is rounded to the rupee, so tiny trades can pass and then fail.)"""
    passing = None
    for capital in range(upto, 0, -step):
        if trade_cost(capital, broker, stop, risk_pct, leverage)["cost_r"] <= cap:
            passing = capital
        else:
            break
    return passing


def affordable(prices: dict[str, float], capital: float, leverage: float = 1.0) -> int:
    return sum(1 for p in prices.values() if p and p <= capital * leverage)


def table(cfg: dict, capitals=CAPITALS, brokers=None, stops=STOPS, prices: dict | None = None) -> dict:
    brokers = brokers or list(PRESETS)
    risk, lev, cap = float(cfg["risk_per_trade_pct"]), float(cfg["leverage"]), float(cfg["max_cost_to_risk"])
    rows = [trade_cost(c, b, s, risk, lev) for c in capitals for b in brokers for s in stops]
    minimums = {b: {s: minimum_capital(b, s, cap, risk, lev) for s in stops} for b in brokers}
    afford = {c: affordable(prices, c, lev) for c in capitals} if prices else {}
    return {"rows": rows, "minimums": minimums, "affordable": afford, "universe_size": len(prices or {}),
            "cap": cap, "risk_pct": risk, "leverage": lev, "capitals": list(capitals), "brokers": brokers,
            "stops": list(stops)}


def text(t: dict) -> str:
    lines = [f"Cost of one trade as a share of the money at risk ({t['risk_pct']:g}% risk, {t['leverage']:g}x, "
             f"your cap {t['cap']:.2f}x). Over the cap, a ticket is blocked.", ""]
    head = f"{'Capital':>9} {'Broker':8}" + "".join(f"{'stop ' + format(s * 100, '.1f') + '%':>14}" for s in t["stops"])
    if t["affordable"]:
        head += f"{'Stocks you can buy':>20}"
    lines.append(head)
    by = {(r["capital"], r["broker"], r["stop"]): r for r in t["rows"]}
    for c in t["capitals"]:
        for b in t["brokers"]:
            cells = []
            for s in t["stops"]:
                r = by[(c, b, s)]
                cells.append(f"{r['cost_r']:.2f}x {'ok' if r['cost_r'] <= t['cap'] else 'BLOCK':>5}")
            row = f"{'Rs ' + format(c, ','):>9} {PRESETS[b].name:8}" + "".join(f"{x:>14}" for x in cells)
            if t["affordable"]:
                row += f"{str(t['affordable'][c]) + ' of ' + str(t['universe_size']):>20}"
            lines.append(row)
    lines.append("")
    for b, per_stop in t["minimums"].items():
        parts = [f"stop {s * 100:.1f}%: " + (f"Rs {m:,}" if m else "never") for s, m in per_stop.items()]
        lines.append(f"{PRESETS[b].name} passes the cost cap from about: " + "; ".join(parts))
    risk_rs = {c: c * t["risk_pct"] / 100 for c in t["capitals"]}
    lines += ["", "1R (the money lost at the stop) is " + ", ".join(f"Rs {v:,.0f} at Rs {c:,}" for c, v in risk_rs.items()) +
              ". An edge of +0.1R to +0.5R per trade, if it were real, is worth 10% to 50% of that per trade."]
    return "\n".join(lines)
