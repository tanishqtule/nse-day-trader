"""Live armour: a kill switch, automatic halts, a cool-down after losses and a market-stress check.

Automatic halts exist because losses change behaviour. Coval & Shumway (2005) found traders with
morning losses took above-average risk in the afternoon; most day traders who persist lose money
(Chague, De-Losso & Giovannetti, Brazil). A halt that you cannot switch off in the moment is the
point: it expires on its own, and `resume` only clears halts you set yourself.
"""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

from .config import Workspace
from .data import IST
from .events import next_business_day


def _now(now=None) -> pd.Timestamp:
    return now if now is not None else pd.Timestamp.now(tz=IST)


def _start_of_day(day: dt.date) -> pd.Timestamp:
    return pd.Timestamp(dt.datetime.combine(day, dt.time(0, 0)), tz=IST)


def load_manual_halt(ws: Workspace) -> dict | None:
    if not ws.halt_path.exists():
        return None
    with open(ws.halt_path, encoding="utf-8") as fh:
        halt = json.load(fh)
    if halt.get("until") and pd.Timestamp(halt["until"]) <= _now():
        return None
    return halt


def set_manual_halt(ws: Workspace, reason: str, days: int | None, now=None) -> dict:
    now = _now(now)
    until = None
    if days:
        until = _start_of_day((now + pd.Timedelta(days=int(days))).date()).isoformat()
    halt = {"kind": "manual", "reason": reason or "manual halt", "since": now.isoformat(timespec="seconds"),
            "until": until}
    ws.ensure()
    with open(ws.halt_path, "w", encoding="utf-8") as fh:
        json.dump(halt, fh, indent=1)
    return halt


def clear_manual_halt(ws: Workspace) -> bool:
    if ws.halt_path.exists():
        ws.halt_path.unlink()
        return True
    return False


def _closed(journal: pd.DataFrame, mode: str) -> pd.DataFrame:
    if journal.empty:
        return journal
    sub = journal[(journal["status"] == "closed") & (journal["mode"] == mode)].copy()
    return sub


def automatic_halts(journal: pd.DataFrame, cfg: dict, now=None) -> list[dict]:
    """Halts triggered by results in the journal for the current mode. Each expires by itself."""
    now = _now(now)
    armour = cfg.get("armour", {})
    capital = float(cfg["capital"])
    halts: list[dict] = []
    closed = _closed(journal, cfg["mode"])
    if not closed.empty:
        closed["day"] = pd.to_datetime(closed["date"]).dt.date
        today = now.date()
        # weekly loss limit
        week_start = today - dt.timedelta(days=today.weekday())
        week_pnl = float(closed.loc[closed["day"] >= week_start, "pnl_net"].sum())
        week_limit = capital * float(armour.get("weekly_loss_limit_pct", 5.0)) / 100.0
        if week_pnl <= -week_limit:
            until = _start_of_day(week_start + dt.timedelta(days=7))
            halts.append({"kind": "weekly_loss", "until": until.isoformat(),
                          "reason": f"lost Rs {-week_pnl:.2f} this week (limit Rs {week_limit:.2f})"})
        # monthly loss limit
        month_start = today.replace(day=1)
        month_pnl = float(closed.loc[closed["day"] >= month_start, "pnl_net"].sum())
        month_limit = capital * float(armour.get("monthly_loss_limit_pct", 10.0)) / 100.0
        if month_pnl <= -month_limit:
            nxt = (month_start + dt.timedelta(days=32)).replace(day=1)
            halts.append({"kind": "monthly_loss", "until": _start_of_day(nxt).isoformat(),
                          "reason": f"lost Rs {-month_pnl:.2f} this month (limit Rs {month_limit:.2f}); "
                                    "re-run fetch and backtest before trading again"})
        # losing days in a row
        by_day = closed.groupby("day")["pnl_net"].sum().sort_index()
        streak = 0
        for pnl in reversed(by_day.to_list()):
            if pnl < 0:
                streak += 1
            else:
                break
        need = int(armour.get("max_losing_days_in_row", 3))
        if streak >= need:
            last_red = by_day.index[-1]
            until = _start_of_day(next_business_day(next_business_day(last_red)))
            halts.append({"kind": "losing_streak", "until": until.isoformat(),
                          "reason": f"{streak} losing days in a row; sit out one trading day"})
    # rule breaks in the last 7 days
    if not journal.empty:
        recent = journal[pd.to_datetime(journal["date"], errors="coerce").dt.date >= (now.date() - dt.timedelta(days=7))]
        breaks = int(recent["rule_break"].fillna(0).astype(int).sum()) if len(recent) else 0
        if breaks > int(armour.get("max_rule_breaks_7d", 1)):
            last_day = pd.to_datetime(recent.loc[recent["rule_break"].fillna(0).astype(int) > 0, "date"]).max().date()
            halts.append({"kind": "rule_breaks", "until": _start_of_day(last_day + dt.timedelta(days=7)).isoformat(),
                          "reason": f"{breaks} rule breaks in 7 days"})
    return [h for h in halts if pd.Timestamp(h["until"]) > now]


def cooldown_until(journal: pd.DataFrame, cfg: dict, now=None) -> pd.Timestamp | None:
    now = _now(now)
    minutes = int(cfg.get("armour", {}).get("cooldown_after_loss_min", 0))
    if minutes <= 0 or journal.empty:
        return None
    today = journal[(journal["date"] == str(now.date())) & (journal["status"] == "closed")
                    & (journal["mode"] == cfg["mode"]) & (journal["pnl_net"] < 0)]
    if today.empty:
        return None
    exits = pd.to_datetime(today["exit_at"], errors="coerce", utc=True).dropna()
    if exits.empty:
        return None
    until = exits.max().tz_convert(IST) + pd.Timedelta(minutes=minutes)
    return until if until > now else None


def state(ws: Workspace, cfg: dict, journal: pd.DataFrame, now=None) -> dict:
    """Everything that can stop a new trade right now, in one place."""
    now = _now(now)
    manual = load_manual_halt(ws)
    auto = automatic_halts(journal, cfg, now)
    cool = cooldown_until(journal, cfg, now)
    return {"manual_halt": manual, "auto_halts": auto, "cooldown_until": cool.isoformat() if cool is not None else None,
            "halted": bool(manual) or bool(auto)}


def describe(st: dict) -> list[str]:
    lines = []
    if st.get("manual_halt"):
        h = st["manual_halt"]
        lines.append(f"HALTED by you: {h.get('reason')} (until {h.get('until') or 'you run resume'})")
    for h in st.get("auto_halts", []):
        lines.append(f"HALTED automatically ({h['kind']}): {h['reason']}. Lifts at {pd.Timestamp(h['until']):%d %b %H:%M}.")
    if st.get("cooldown_until"):
        lines.append(f"Cooling down after a loss until {pd.Timestamp(st['cooldown_until']):%H:%M}.")
    return lines


def market_from_open(index_frame: pd.DataFrame | None, now=None) -> float | None:
    """NIFTY 50 move since today's open, using the latest completed 5-minute bar."""
    if index_frame is None or index_frame.empty:
        return None
    now = _now(now)
    done = index_frame[(index_frame.index + pd.Timedelta(minutes=5) <= now) &
                       (np.array(index_frame.index.date) == now.date())]
    if done.empty or not float(done["open"].iloc[0]) > 0:
        return None
    return float(done["close"].iloc[-1]) / float(done["open"].iloc[0]) - 1.0


def market_move(index_frame: pd.DataFrame | None, now=None) -> float | None:
    """NIFTY 50 move from yesterday's close using the latest completed 5-minute bar."""
    if index_frame is None or index_frame.empty:
        return None
    now = _now(now)
    done = index_frame[index_frame.index + pd.Timedelta(minutes=5) <= now]
    if done.empty:
        return None
    today = now.date()
    dates = np.array(done.index.date)
    prev = done[dates < today]
    cur = done[dates == today]
    if prev.empty or cur.empty:
        return None
    prev_close = float(prev["close"].iloc[-1])
    return float(cur["close"].iloc[-1]) / prev_close - 1.0 if prev_close > 0 else None
