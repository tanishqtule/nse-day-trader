"""Indian intraday (MIS) equity trading costs on NSE.

Every rate here can change. Broker fees were checked against each broker's own pricing page
on the date in `verified`; statutory rates come from the published schedules. Confirm on your
broker's contract note after your first trade, and edit `custom_fees` if anything differs.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class BrokerFees:
    name: str
    pct: float                    # brokerage per executed order, in percent of order value
    cap: float                    # brokerage ceiling per executed order, rupees
    min_fee: float = 0.0          # minimum brokerage per order, rupees (0 = none)
    min_fee_pct_cap: float | None = None  # Groww: the minimum is the lower of Rs 5 or 2.5% of value
    amc_annual: float = 0.0       # demat annual maintenance charge, rupees incl. GST
    source: str = ""
    verified: str = ""
    # Intraday auto square-off for stocks in NSE's closing auction (all F&O stocks, incl. NIFTY 50)
    auto_square_off: str = "15:05"
    auto_square_off_charge: float = 59.0  # rupees incl. GST, per position/order squared off by the broker
    square_off_source: str = ""


PRESETS: dict[str, BrokerFees] = {
    "groww": BrokerFees(
        "Groww", pct=0.1, cap=20.0, min_fee=5.0, min_fee_pct_cap=2.5, amc_annual=0.0,
        source="https://groww.in/pricing", verified="2026-10-26",
        # Groww's help page says Rs 50 + GST per position left open after 3:20 PM; a broker survey
        # (13 Oct 2026) reports 3:05 PM for F&O-enabled stocks under its risk policy. Use the earlier one.
        auto_square_off="15:05", auto_square_off_charge=59.0,
        square_off_source="https://groww.in/help/stocks,-f&o,-ipo-&-mtf/sx-pricing/what-are-intraday-charges",
    ),
    "dhan": BrokerFees(
        "Dhan", pct=0.03, cap=20.0, min_fee=0.0, amc_annual=0.0,
        source="https://dhan.co/pricing", verified="2026-10-26",
        auto_square_off="15:10", auto_square_off_charge=23.60,
        square_off_source="https://dhan.co/support/general/market-session-status-and-timing/what-are-the-dhan-intraday-auto-square-off-timings/",
    ),
    "zerodha": BrokerFees(
        "Zerodha", pct=0.03, cap=20.0, min_fee=0.0, amc_annual=354.0,
        source="https://zerodha.com/charges", verified="2026-10-26",
        auto_square_off="15:12", auto_square_off_charge=59.0,
        square_off_source="https://support.zerodha.com/category/trading-and-markets/trading-faqs/market-sessions/articles/intraday-auto-square-off-timings",
    ),
}

# Statutory and exchange charges for NSE equity intraday, in percent of turnover.
STATUTORY = {
    "stt_sell_pct": 0.025,        # Securities Transaction Tax, sell side only
    "exchange_txn_pct": 0.00307,  # NSE transaction charge, both sides (approx.)
    "sebi_fee_pct": 0.0001,       # Rs 10 per crore, both sides
    "ipft_pct": 0.0001,           # NSE investor protection fund, both sides (approx.)
    "gst_pct": 18.0,              # on brokerage + exchange + SEBI + IPFT
    "stamp_buy_pct": 0.003,       # stamp duty, buy side only (intraday)
}


def fees_from_config(cfg: dict) -> BrokerFees:
    broker = cfg.get("broker", "groww")
    if broker == "custom":
        c = cfg.get("custom_fees", {})
        return BrokerFees(
            "Custom", pct=float(c.get("pct", 0.03)), cap=float(c.get("cap", 20.0)),
            min_fee=float(c.get("min_fee", 0.0)), min_fee_pct_cap=c.get("min_fee_pct_cap"),
            amc_annual=float(c.get("amc_annual", 0.0)), source="your config", verified="you",
            auto_square_off=str(c.get("auto_square_off", "15:05")),
            auto_square_off_charge=float(c.get("auto_square_off_charge", 59.0)),
        )
    return PRESETS[broker]


def round_half_up(x: float) -> float:
    return float(math.floor(x + 0.5))


def brokerage(order_value: float, fees: BrokerFees) -> float:
    """Brokerage for one executed order."""
    if order_value <= 0:
        return 0.0
    fee = min(fees.cap, order_value * fees.pct / 100.0)
    if fees.min_fee and fee < fees.min_fee:
        floor = fees.min_fee
        if fees.min_fee_pct_cap is not None:
            floor = min(fees.min_fee, order_value * fees.min_fee_pct_cap / 100.0)
        fee = max(fee, floor)
    return fee


def round_trip(entry: float, exit_: float, qty: int, side: str, fees: BrokerFees,
               cost_mult: float = 1.0) -> dict:
    """All charges for opening and closing one intraday position.

    For a long trade you buy at entry and sell at exit; for a short trade you sell at entry
    and buy back at exit. STT applies to the sell leg, stamp duty to the buy leg.
    """
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short'")
    buy_px, sell_px = (entry, exit_) if side == "long" else (exit_, entry)
    buy_value, sell_value = qty * buy_px, qty * sell_px
    turnover = buy_value + sell_value
    brk = brokerage(buy_value, fees) + brokerage(sell_value, fees)
    stt = round_half_up(sell_value * STATUTORY["stt_sell_pct"] / 100.0)
    exchange = turnover * STATUTORY["exchange_txn_pct"] / 100.0
    sebi = turnover * STATUTORY["sebi_fee_pct"] / 100.0
    ipft = turnover * STATUTORY["ipft_pct"] / 100.0
    gst = (brk + exchange + sebi + ipft) * STATUTORY["gst_pct"] / 100.0
    stamp = buy_value * STATUTORY["stamp_buy_pct"] / 100.0
    total = (brk + stt + exchange + sebi + ipft + gst + stamp) * cost_mult
    return {
        "brokerage": brk, "stt": stt, "exchange": exchange, "sebi": sebi, "ipft": ipft,
        "gst": gst, "stamp": stamp, "total": total,
        "pct_of_entry_value": (total / (qty * entry) * 100.0) if qty and entry else float("nan"),
    }


def breakeven_table(sizes: list[float], brokers: list[str]) -> list[dict]:
    """Round-trip cost and the price move needed to break even, for each trade size."""
    rows = []
    for size in sizes:
        row: dict = {"trade_value": size}
        for key in brokers:
            fees = PRESETS[key]
            # Model a trade of exactly `size` rupees: 1 share priced at `size`.
            c = round_trip(size, size, 1, "long", fees)
            row[key] = c["total"]
            row[key + "_pct"] = c["total"] / size * 100.0
        rows.append(row)
    return rows


# NSE cash-segment tick sizes by price, effective 15 April 2025 (check NSE circulars for changes).
TICK_TABLE = [(250.0, 0.01), (1000.0, 0.05), (5000.0, 0.10), (10000.0, 0.50), (20000.0, 1.00)]


def tick_size(price: float) -> float:
    for upper, tick in TICK_TABLE:
        if price <= upper:
            return tick
    return 5.0


def round_to_tick(price: float, direction: str = "nearest") -> float:
    """Round a price to a valid NSE tick: 'down', 'up' or 'nearest'."""
    tick = tick_size(price)
    steps = price / tick
    if direction == "down":
        n = math.floor(steps + 1e-9)
    elif direction == "up":
        n = math.ceil(steps - 1e-9)
    else:
        n = math.floor(steps + 0.5)
    return round(n * tick, 2)
