"""Results-day calendar. Prices jump around company results, so the armour skips a stock on its
results day and on the next trading day.

Sources:
- Yahoo Finance earnings dates, which include past dates and are used for backtests.
- NSE's board-meeting list (nseindia.com), which carries upcoming results meetings for live scans.

Both are unofficial feeds and can miss an event. When in doubt, check the company's NSE
announcements.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.request

import pandas as pd

from .config import Workspace
from .data import IST, to_yahoo

NSE_EVENT_CALENDAR = "https://www.nseindia.com/api/event-calendar?index=equities"   # all upcoming board meetings
NSE_BOARD_MEETINGS = "https://www.nseindia.com/api/corporate-board-meetings?index=equities"  # latest 20 only
MAX_AGE_DAYS = 3


def next_business_day(day: dt.date) -> dt.date:
    nxt = day + dt.timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += dt.timedelta(days=1)
    return nxt


def blackout_dates(event_dates) -> set:
    """Each results date blocks that day and the next weekday (results often land after the close)."""
    out = set()
    for d in event_dates:
        out.add(d)
        out.add(next_business_day(d))
    return out


def yahoo_results_dates(symbols: list[str], log=print, pause: float = 0.3) -> dict[str, list[str]]:
    try:
        import yfinance as yf
    except ImportError:  # pragma: no cover
        log("  yfinance not installed; skipping Yahoo results dates")
        return {}
    out: dict[str, list[str]] = {}
    for sym in symbols:
        try:
            frame = yf.Ticker(to_yahoo(sym)).get_earnings_dates(limit=24)
        except Exception as exc:  # network and parsing errors vary by version
            log(f"  no results dates for {sym}: {exc}")
            continue
        if frame is None or frame.empty:
            continue
        idx = pd.DatetimeIndex(frame.index)
        idx = idx.tz_localize("UTC") if idx.tz is None else idx
        out[sym] = sorted({str(t.tz_convert(IST).date()) for t in idx})
        time.sleep(pause)
    return out


def _nse_rows(url: str, log) -> list:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            rows = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        log(f"  could not read {url}: {exc}")
        return []
    if isinstance(rows, dict):
        rows = rows.get("data", [])
    return rows if isinstance(rows, list) else []


def nse_board_meetings(symbols: list[str], log=print) -> dict[str, list[str]]:
    """Upcoming results meetings from NSE's event calendar (checked 27 Oct 2026: about 740 upcoming
    events), plus the latest board-meeting intimations."""
    wanted = {s.upper() for s in symbols}
    out: dict[str, set] = {}
    for url, sym_key, date_key, text_keys in (
            (NSE_EVENT_CALENDAR, "symbol", "date", ("purpose", "bm_desc")),
            (NSE_BOARD_MEETINGS, "bm_symbol", "bm_date", ("bm_purpose", "bm_desc"))):
        for row in _nse_rows(url, log):
            sym = str(row.get(sym_key, "")).upper()
            purpose = " ".join(str(row.get(k, "")) for k in text_keys).lower()
            if sym not in wanted or not any(w in purpose for w in ("result", "financial")):
                continue
            try:
                day = dt.datetime.strptime(str(row.get(date_key)), "%d-%b-%Y").date()
            except ValueError:
                continue
            out.setdefault(sym, set()).add(str(day))
    return {k: sorted(v) for k, v in out.items()}


def refresh(ws: Workspace, symbols: list[str], log=print, force: bool = False) -> dict:
    """Download results dates (Yahoo history + NSE upcoming) and cache them in events.json."""
    if ws.events_path.exists() and not force:
        with open(ws.events_path, encoding="utf-8") as fh:
            cached = json.load(fh)
        if time.time() - cached.get("fetched_at", 0) < MAX_AGE_DAYS * 86400 and \
                set(symbols) <= set(cached.get("symbols", [])):
            return cached
    log(f"  downloading results dates for {len(symbols)} stocks...")
    yahoo = yahoo_results_dates(symbols, log=log)
    nse = nse_board_meetings(symbols, log=log)
    payload = {"fetched_at": time.time(), "symbols": sorted(symbols), "yahoo": yahoo, "nse": nse}
    ws.ensure()
    with open(ws.events_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=1)
    return payload


def load_blackout(ws: Workspace) -> dict[str, set]:
    if not ws.events_path.exists():
        return {}
    with open(ws.events_path, encoding="utf-8") as fh:
        payload = json.load(fh)
    out: dict[str, set] = {}
    for source in ("yahoo", "nse"):
        for sym, dates in payload.get(source, {}).items():
            days = {dt.date.fromisoformat(d) for d in dates}
            out.setdefault(sym, set()).update(blackout_dates(days))
    return out
