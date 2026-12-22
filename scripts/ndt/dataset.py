"""Load bars for backtests, live scans and paper settlement from the configured data source.

- data_source "upstox" (default): about 5 years of 5-minute history (from January 2022), today's
  bars from the intraday endpoint, hourly bars built by resampling the 5-minute bars. The
  09:15 volume is included, so stocks in play uses the paper's 5-minute opening window.
- data_source "yahoo": about 60 days of 5-minute bars (growing with each fetch) and about 2-3
  years of hourly bars. Most 09:15 bars show zero volume, so the opening window is 10 minutes.

Backtests on the NIFTY 50 use point-in-time membership (membership.py): a stock is only traded
on days it was in the index.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from . import data, membership, universe, upstox
from .bars import (OPENING_MINUTES, UPSTOX_OPENING_MINUTES, DayBars, rank_relative_volume, resample_hourly,
                   split_days)
from .config import Workspace
from .data import INDEX_SYMBOL, IST
from .events import next_business_day
from .setups import SUITES

YAHOO_PERIOD = {"5m": "60d", "1h": "730d"}
LIVE_HISTORY_DAYS = 40
_RECENT: dict = {}           # live scans: (path, mtime) -> last LIVE_HISTORY_DAYS of bars
_CHECKED: dict = {}          # live scans: date -> True once the history cache was brought up to date
_INTRADAY: dict = {}         # live scans: instrument key -> (fetched at, today's bars), reused for 60 s


def _intraday_cached(key: str, now: pd.Timestamp) -> pd.DataFrame:
    hit = _INTRADAY.get(key)
    if hit is not None and abs((now - hit[0]).total_seconds()) < 60:
        return hit[1]
    frame = upstox.intraday(key)
    _INTRADAY[key] = (now, frame)
    return frame


def source(cfg: dict) -> str:
    return cfg.get("data_source", "upstox")


def open_minutes(cfg: dict) -> int:
    return UPSTOX_OPENING_MINUTES if source(cfg) == "upstox" else OPENING_MINUTES


def history_folder(ws: Workspace, cfg: dict, suite: str = "5m"):
    if source(cfg) == "upstox":
        return ws.data_dir_for("5m", "upstox")
    return ws.data_dir_for(SUITES[suite]["interval"])


def load_frame(ws: Workspace, cfg: dict, symbol: str, suite: str = "5m") -> pd.DataFrame | None:
    frame = data.load_cached(history_folder(ws, cfg, suite), symbol)
    if frame is not None and suite == "1h" and source(cfg) == "upstox":
        frame = resample_hourly(frame)
    return frame


# ---- backtests -----------------------------------------------------------------------------------

def backtest_universe(ws: Workspace, cfg: dict, log=print) -> tuple[list[str], membership.Membership | None]:
    """Symbols to backtest and, for the NIFTY 50, who was a member on each day."""
    current = universe.resolve(cfg, ws, log=log)
    mem = membership.for_config(cfg, current)
    if mem is None:
        return current, None
    if mem.stale:
        log("  NOTE: the NIFTY 50 list changed after 26 Oct 2026. Days after that use today's list; "
            "check membership.py for the change date.")
    start = dt.date.fromisoformat(str(cfg.get("history_start", "2022-01-01")))
    return [s for s in mem.all_since(start) if s not in membership.UNAVAILABLE], mem


def load_days(ws: Workspace, cfg: dict, symbols: list[str], suite: str,
              mem: membership.Membership | None = None) -> tuple[list[DayBars], list[str], dict]:
    bar_min = SUITES[suite]["bar_min"]
    om = open_minutes(cfg)
    days, used = [], []
    for sym in symbols:
        frame = load_frame(ws, cfg, sym, suite)
        if frame is None or frame.empty:
            continue
        sym_days = split_days(sym, frame, bar_min=bar_min, open_minutes=om)
        if mem is not None:
            sym_days = [d for d in sym_days if mem.is_member(sym, d.day)]
        if sym_days:
            days += sym_days
            used.append(sym)
    rank_relative_volume(days)      # hourly suite: first-hour volume, known when its signals fire
    index_frame = load_frame(ws, cfg, INDEX_SYMBOL, suite)
    index_days = ({d.day: d for d in split_days(INDEX_SYMBOL, index_frame, bar_min=bar_min, open_minutes=om)}
                  if index_frame is not None else {})
    return days, used, index_days


# ---- downloads ------------------------------------------------------------------------------------

def fetch_history(ws: Workspace, cfg: dict, log=print, today: dt.date | None = None,
                  symbols: list[str] | None = None) -> dict:
    """Bring the price history up to date. Upstox: every month not yet cached. Yahoo: 60 days of
    5-minute and about 2 years of hourly bars. Falls back to Yahoo if Upstox stops answering."""
    today = today or pd.Timestamp.now(tz=IST).date()
    if symbols is None:
        symbols, _ = backtest_universe(ws, cfg, log=log)
    if source(cfg) == "upstox":
        try:
            master = upstox.load_master(ws.upstox_master_path)
            start = dt.date.fromisoformat(str(cfg.get("history_start", "2022-01-01")))
            log(f"Updating Upstox 5-minute history for {len(symbols)} stocks and the NIFTY 50 index "
                f"(the first run downloads about 5 years and takes 30-60 minutes; later runs take a minute)...")
            res = upstox.update_cache(ws.data_dir_for("5m", "upstox"), symbols + [INDEX_SYMBOL], master, start,
                                      today, today=today, log=log)
            if res["missing"]:
                log(f"  not available from Upstox: {', '.join(res['missing'])}")
            if res["failed"]:
                log(f"  some months failed (they will be retried next time): {', '.join(res['failed'])}")
            res["source"] = "upstox"
            return res
        except upstox.SourceError as exc:
            log(f"Upstox did not work ({exc}). Using Yahoo instead for this run: set \"data_source\": \"yahoo\" "
                "in config.json if this keeps happening.")
    out = {"source": "yahoo", "saved": [], "missing": []}
    for interval in ("5m", "1h"):
        if interval == "1h" and not cfg["hourly"]["enabled"]:
            continue
        log(f"Downloading {YAHOO_PERIOD[interval]} of Yahoo {interval} bars for {len(symbols)} stocks...")
        got, missing = data.fetch(symbols + [INDEX_SYMBOL], period=YAHOO_PERIOD[interval], interval=interval, log=log)
        for sym, frame in got.items():
            data.save_merged(ws.data_dir_for(interval), sym, frame)
        out["saved"] += [s for s in got if interval == "5m"]
        out["missing"] += [s for s in missing if interval == "5m"]
    return out


# ---- live scans --------------------------------------------------------------------------------

def _recent_history(ws: Workspace, cfg: dict, symbol: str, now: pd.Timestamp) -> pd.DataFrame | None:
    path = data.cache_file(history_folder(ws, cfg), symbol)
    if not path.exists():
        return None
    key = (str(path), path.stat().st_mtime)
    frame = _RECENT.get(key)
    if frame is None:
        full = data.load_cached(history_folder(ws, cfg), symbol)
        if full is None:
            return None
        frame = full[full.index >= now - pd.Timedelta(days=LIVE_HISTORY_DAYS)]
        _RECENT[key] = frame
    return frame[np.array(frame.index.date) < now.date()]


def _ensure_recent_history(ws: Workspace, cfg: dict, symbols: list[str], now: pd.Timestamp, log) -> None:
    """Before the first live scan of a day, make sure the cache holds the previous session."""
    if _CHECKED.get(now.date()):
        return
    _CHECKED[now.date()] = True
    probe = _recent_history(ws, cfg, symbols[0], now) if symbols else None
    last = probe.index.max().date() if probe is not None and not probe.empty else None
    prev_weekday = now.date() - dt.timedelta(days=1)
    while prev_weekday.weekday() >= 5:
        prev_weekday -= dt.timedelta(days=1)
    if last is not None and last >= prev_weekday:
        return
    log(f"  price history ends {last or 'nowhere'}; updating it first (about a minute)...")
    fetch_history(ws, cfg, log=lambda m: None, today=now.date(), symbols=symbols)


def completed(frame: pd.DataFrame, now: pd.Timestamp, bar_min: int) -> pd.DataFrame:
    return frame[frame.index + pd.Timedelta(minutes=bar_min) <= now]


def feed_lag_minutes(newest_bar_start: pd.Timestamp, now: pd.Timestamp, bar_min: int) -> float:
    """How far the newest bar in the feed (including the one still forming) is behind the bar slot
    that is open right now. A live feed gives 0; a feed one bar behind gives one bar's minutes."""
    if newest_bar_start.date() != now.date():
        return float("inf")
    minute_now = now.hour * 60 + now.minute
    slot = data.OPEN_MIN + max(0, (minute_now - data.OPEN_MIN) // bar_min) * bar_min
    newest = newest_bar_start.hour * 60 + newest_bar_start.minute
    return float(max(0, slot - newest))


def today_days(ws: Workspace, cfg: dict, symbols: list[str], suite: str, now: pd.Timestamp,
               log=print) -> tuple[dict[str, DayBars], list[float], str]:
    """Today's session so far (completed bars only) for each symbol, the feed lag per symbol in
    minutes, and the source actually used."""
    bar_min = SUITES[suite]["bar_min"]
    om = open_minutes(cfg)
    frames: dict[str, pd.DataFrame] = {}
    newest: dict[str, pd.Timestamp] = {}
    used = source(cfg)
    if used == "upstox":
        try:
            _ensure_recent_history(ws, cfg, symbols, now, log)
            master = upstox.load_master(ws.upstox_master_path)
            failures = 0
            for sym in symbols:
                key = upstox.instrument_key(sym, master)
                if key is None:
                    continue
                try:
                    today = _intraday_cached(key, now)
                except upstox.SourceError:
                    failures += 1
                    continue
                hist = _recent_history(ws, cfg, sym, now)
                if today.empty:
                    continue
                newest[sym] = today.index.max()
                frames[sym] = pd.concat([hist, today]) if hist is not None and not hist.empty else today
            if symbols and failures == len(symbols):
                raise upstox.SourceError("no symbol answered")
        except upstox.SourceError as exc:
            log(f"  Upstox live bars failed ({exc}); using Yahoo for this scan.")
            used, frames, newest = "yahoo", {}, {}
    if used == "yahoo":
        interval = SUITES[suite]["interval"]
        got, missing = data.fetch(symbols, period="5d", interval=interval, log=log)
        if missing:
            log(f"  no {interval} data for: {', '.join(missing)}")
        for sym, frame in got.items():
            merged = data.save_merged(ws.data_dir_for(interval), sym, frame)
            frames[sym] = merged[merged.index >= now - pd.Timedelta(days=LIVE_HISTORY_DAYS)]
            newest[sym] = merged.index.max()
        om = OPENING_MINUTES
    out: dict[str, DayBars] = {}
    lags: list[float] = []
    for sym, frame in frames.items():
        if suite == "1h" and used == "upstox":
            frame = resample_hourly(frame)
        days = split_days(sym, completed(frame, now, bar_min), keep_partial_last=True, bar_min=bar_min,
                          open_minutes=om)
        if not days or days[-1].day != now.date():
            continue
        out[sym] = days[-1]
        lags.append(feed_lag_minutes(newest[sym], now, 5 if used == "upstox" else bar_min))
    rank_relative_volume(list(out.values()))
    return out, lags, used


def index_frame_today(ws: Workspace, cfg: dict, now: pd.Timestamp, log=print) -> pd.DataFrame | None:
    """NIFTY 50 5-minute bars for the last few sessions including today (for the stress check)."""
    if source(cfg) == "upstox":
        try:
            hist = _recent_history(ws, cfg, INDEX_SYMBOL, now)
            today = _intraday_cached(upstox.INDEX_KEYS[INDEX_SYMBOL], now)
            if not today.empty:
                return pd.concat([hist, today]) if hist is not None and not hist.empty else today
        except upstox.SourceError as exc:
            log(f"  Upstox index bars failed ({exc}); trying Yahoo.")
    got, _ = data.fetch([INDEX_SYMBOL], period="5d", interval="5m", log=log)
    if INDEX_SYMBOL not in got:
        return None
    return data.save_merged(ws.data_dir, INDEX_SYMBOL, got[INDEX_SYMBOL])


# ---- 1-minute bars for the late-entry test -------------------------------------------------------

def minute_bars(ws: Workspace, cfg: dict, symbol: str, day: dt.date, master: dict | None = None,
                log=print) -> pd.DataFrame | None:
    """One session of 1-minute bars from Upstox, cached per day in data/upstox_1m/<SYMBOL>/.
    None when the source is Yahoo (it keeps 1-minute bars for only a few weeks) or has no data."""
    if source(cfg) != "upstox":
        return None
    folder = ws.minute_dir(symbol)
    name = str(day)
    cached = data.load_cached(folder, name)
    if cached is not None:
        return cached
    if (folder / f"{name}.none").exists():
        return None
    master = master or upstox.load_master(ws.upstox_master_path)
    key = upstox.instrument_key(symbol, master)
    if key is None:
        return None
    frame = upstox.history(key, day, day, minutes=1, log=log)
    folder.mkdir(parents=True, exist_ok=True)
    if frame.empty:
        (folder / f"{name}.none").write_text("no 1-minute bars from Upstox\n", encoding="utf-8")
        return None
    data.save_merged(folder, name, frame, compressed=True)
    return frame


def prefetch_minutes(ws: Workspace, cfg: dict, pairs: list, log=print, workers: int = 4) -> int:
    """Download the 1-minute sessions in `pairs` [(symbol, day)] that are not cached yet, in parallel."""
    import concurrent.futures
    if source(cfg) != "upstox" or not pairs:
        return 0
    todo = [(s, d) for s, d in pairs
            if not data.cache_file(ws.minute_dir(s), str(d)).exists() and not (ws.minute_dir(s) / f"{d}.none").exists()]
    if not todo:
        return 0
    master = upstox.load_master(ws.upstox_master_path)
    log(f"  downloading {len(todo)} one-minute sessions for the late-entry test...")
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(minute_bars, ws, cfg, s, d, master, lambda m: None) for s, d in todo]
        for fut in concurrent.futures.as_completed(futures):
            try:
                fut.result()
                done += 1
            except upstox.SourceError as exc:
                log(f"  a 1-minute download failed: {exc}")
                if "login" in str(exc):
                    break
    return done


# ---- paper settlement --------------------------------------------------------------------------

def day_bars(ws: Workspace, cfg: dict, symbol: str, day: dt.date, suite: str, now: pd.Timestamp,
             log=print) -> DayBars | None:
    """One full session of bars for settling a paper trade."""
    bar_min = SUITES[suite]["bar_min"]
    if source(cfg) == "upstox":
        raw = data.load_cached(history_folder(ws, cfg), symbol)       # 5-minute bars
        have = raw is not None and (np.array(raw.index.date) == day).any()
        if not have:
            try:
                master = upstox.load_master(ws.upstox_master_path)
                key = upstox.instrument_key(symbol, master)
                if key is not None:
                    bars = upstox.intraday(key) if day == now.date() else upstox.history(key, day, day)
                    if not bars.empty:
                        raw = pd.concat([raw, bars]) if raw is not None else bars
                        raw = raw[~raw.index.duplicated(keep="last")].sort_index()
            except upstox.SourceError as exc:
                log(f"  Upstox could not supply {symbol} {day}: {exc}")
        frame = resample_hourly(raw) if (raw is not None and suite == "1h") else raw
    else:
        frame = load_frame(ws, cfg, symbol, suite)
        if frame is None or not (np.array(frame.index.date) == day).any():
            interval = SUITES[suite]["interval"]
            got, _ = data.fetch([symbol], period="1mo", interval=interval, log=log)
            if symbol in got:
                frame = data.save_merged(ws.data_dir_for(interval), symbol, got[symbol])
    if frame is None:
        return None
    days = [d for d in split_days(symbol, frame, bar_min=bar_min, open_minutes=open_minutes(cfg)) if d.day == day]
    return days[0] if days else None


def previous_session(day: dt.date) -> dt.date:
    d = day - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


__all__ = ["source", "open_minutes", "history_folder", "load_frame", "backtest_universe", "load_days",
           "fetch_history", "today_days", "index_frame_today", "day_bars", "feed_lag_minutes", "completed",
           "next_business_day", "previous_session", "minute_bars", "prefetch_minutes"]
