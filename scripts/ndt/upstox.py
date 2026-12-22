"""Price data from Upstox's public candle API: about 5 years of 5-minute NSE history, and today's bars.

Why this source: Yahoo keeps only about 60 days of 5-minute bars and reports zero volume for the
09:15 bar on most days. Upstox serves 1-minute-and-up candles back to January 2022, with the
09:15 volume included. On 27 Oct 2026 these two endpoints answered without a login or API key:

    /v3/historical-candle/{instrument_key}/minutes/{n}/{to_date}/{from_date}   (at most one month)
    /v3/historical-candle/intraday/{instrument_key}/minutes/{n}                (today's session)

That can change. If it does, `fetch` falls back to Yahoo and says so. This module only reads
prices: it holds no credentials and cannot place orders. Use it for personal research and keep
the request rate low (the limiter below spaces requests out and backs off when asked to).

Data notes, checked on 27 Oct 2026:
- Splits and bonuses are adjusted (Bajaj Finance, June 2025). Demergers are not (Tata Motors ->
  TMPV dropped from ~Rs 661 to ~Rs 400 on 14 Oct 2025). bars.split_days treats an overnight gap
  of more than 20% as a corporate action and restarts its look-back windows there.
- Delisted companies are not served (HDFC Ltd, merged into HDFC Bank in July 2023).
- Candles are labelled by their start time in IST. After 15:15 the F&O stocks are in the closing
  auction (from 3 Aug 2026), so those bars are auction prints; the toolkit exits at 15:00.
"""
from __future__ import annotations

import collections
import concurrent.futures
import datetime as dt
import gzip
import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

from .data import IST, normalize

API = "https://api.upstox.com/v3/historical-candle"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
INDEX_KEYS = {"^NSEI": "NSE_INDEX|Nifty 50"}
FIRST_DAY = dt.date(2022, 1, 1)        # minute and hour candles start in January 2022
MASTER_MAX_AGE_DAYS = 7
USER_AGENT = "Mozilla/5.0 (nse-day-trader research; read-only)"
# Renamed symbols: the name NSE used while the stock was in the index -> today's trading symbol.
RENAMED = {"LTIM": "LTM", "TATAMOTORS": "TMPV", "ZOMATO": "ETERNAL"}


class SourceError(RuntimeError):
    """The source could not be reached or refused the request."""


class RateLimiter:
    """Space requests out: at most `per_sec` a second, `per_min` a minute, `per_30min` per 30 minutes."""

    def __init__(self, per_sec: float = 4.0, per_min: int = 400, per_30min: int = 1800, clock=time.monotonic,
                 sleep=time.sleep):
        self.gap = 1.0 / per_sec
        self.per_min, self.per_30min = per_min, per_30min
        self.clock, self.sleep = clock, sleep
        self.stamps: collections.deque = collections.deque()
        self.last = -1e9
        self.lock = threading.Lock()

    def wait(self) -> None:
        while True:
            with self.lock:
                now = self.clock()
                while self.stamps and now - self.stamps[0] > 1800:
                    self.stamps.popleft()
                recent_min = sum(1 for s in self.stamps if now - s <= 60)
                pause = 0.0
                if now - self.last < self.gap:
                    pause = self.gap - (now - self.last)
                if recent_min >= self.per_min:
                    first_in_min = next(s for s in self.stamps if now - s <= 60)
                    pause = max(pause, 60 - (now - first_in_min) + 0.05)
                if len(self.stamps) >= self.per_30min:
                    pause = max(pause, 1800 - (now - self.stamps[0]) + 0.05)
                if pause <= 0:
                    self.last = now
                    self.stamps.append(now)
                    return
            self.sleep(pause)


_LIMITER = RateLimiter()


def _get(url: str, limiter: RateLimiter | None = None, retries: int = 4, timeout: float = 30.0,
         opener=None) -> bytes:
    limiter = limiter or _LIMITER
    opener = opener or urllib.request.urlopen
    delay = 5.0
    last_exc: Exception | None = None
    for attempt in range(retries):
        limiter.wait()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with opener(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()[:300].decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
            if exc.code == 400:
                raise SourceError(f"Upstox refused the request: {body}") from exc
            if exc.code in (401, 403):
                raise SourceError(f"Upstox now asks for a login ({exc.code}); use Yahoo instead") from exc
            last_exc = exc
            if exc.code == 429:
                limiter.sleep(30.0 * (attempt + 1))
                continue
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
        limiter.sleep(delay)
        delay *= 2
    raise SourceError(f"Upstox did not answer after {retries} tries: {last_exc}")


def parse_candles(payload: bytes | str | dict) -> pd.DataFrame:
    """Turn an Upstox candle response into a normalized OHLCV frame (IST, regular session)."""
    obj = json.loads(payload) if isinstance(payload, (bytes, str)) else payload
    if obj.get("status") != "success":
        raise SourceError(f"Upstox answered: {str(obj)[:200]}")
    candles = obj.get("data", {}).get("candles", []) or []
    if not candles:
        return normalize(pd.DataFrame(columns=["open", "high", "low", "close", "volume"]))
    frame = pd.DataFrame([c[:6] for c in candles], columns=["time", "open", "high", "low", "close", "volume"])
    idx = pd.DatetimeIndex(pd.to_datetime(frame["time"], utc=True)).tz_convert(IST)
    frame = frame.drop(columns=["time"]).set_index(idx)
    return normalize(frame)


# ---- instruments -------------------------------------------------------------------------------

def load_master(cache: Path, refresh: bool = False, limiter: RateLimiter | None = None) -> dict[str, str]:
    """Map NSE trading symbol -> Upstox instrument key for NSE equities (cached for a week)."""
    cache = Path(cache)
    if cache.exists() and not refresh and time.time() - cache.stat().st_mtime < MASTER_MAX_AGE_DAYS * 86400:
        with open(cache, encoding="utf-8") as fh:
            return json.load(fh)
    raw = _get(INSTRUMENTS_URL, limiter=limiter, timeout=60)
    rows = json.load(io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(raw)), encoding="utf-8"))
    keys = {}
    for r in rows:
        if r.get("segment") == "NSE_EQ" and r.get("instrument_type") in ("EQ", "BE", "BZ"):
            keys[str(r.get("trading_symbol", "")).upper()] = r.get("instrument_key")
    cache.parent.mkdir(parents=True, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump(keys, fh)
    return keys


def instrument_key(symbol: str, master: dict[str, str]) -> str | None:
    s = symbol.strip().upper()
    if s in INDEX_KEYS:
        return INDEX_KEYS[s]
    return master.get(s) or master.get(RENAMED.get(s, s))


# ---- downloads -----------------------------------------------------------------------------------

def month_windows(start: dt.date, end: dt.date) -> list[tuple[dt.date, dt.date]]:
    """Calendar-month windows covering start..end (the API allows at most one month per request)."""
    out = []
    cur = dt.date(start.year, start.month, 1)
    while cur <= end:
        nxt = dt.date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
        out.append((max(cur, start), min(nxt - dt.timedelta(days=1), end)))
        cur = nxt
    return out


def history(key: str, start: dt.date, end: dt.date, minutes: int = 5, limiter: RateLimiter | None = None,
            skip_months: set | None = None, log=print) -> pd.DataFrame:
    parts = []
    for a, b in month_windows(max(start, FIRST_DAY), end):
        if skip_months and (a.year, a.month) in skip_months:
            continue
        url = f"{API}/{urllib.parse.quote(key, safe='')}/minutes/{minutes}/{b.isoformat()}/{a.isoformat()}"
        parts.append(parse_candles(_get(url, limiter=limiter)))
    parts = [p for p in parts if not p.empty]
    if not parts:
        return normalize(pd.DataFrame(columns=["open", "high", "low", "close", "volume"]))
    out = pd.concat(parts)
    return out[~out.index.duplicated(keep="last")].sort_index()


def intraday(key: str, minutes: int = 5, limiter: RateLimiter | None = None) -> pd.DataFrame:
    url = f"{API}/intraday/{urllib.parse.quote(key, safe='')}/minutes/{minutes}"
    return parse_candles(_get(url, limiter=limiter, retries=2, timeout=15))


def _month_end(year: int, month: int) -> dt.date:
    return dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)


def update_cache(folder: Path, symbols: list[str], master: dict[str, str], start: dt.date, end: dt.date,
                 today: dt.date, log=print, limiter: RateLimiter | None = None, workers: int = 4) -> dict:
    """Download every month not yet cached for each symbol, and merge it into folder/<SYMBOL>.csv.gz.

    Finished months are remembered in folder/_months.json, so later runs only fetch the current
    month. Returns {"saved": [...], "missing": [...], "failed": {symbol: error}, "requests": n}."""
    from .data import save_merged   # local import keeps this module importable on its own
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "_months.json"
    manifest = {}
    if manifest_path.exists():
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
    saved, missing, failed, requests = [], [], {}, 0
    for n, sym in enumerate(symbols, start=1):
        key = instrument_key(sym, master)
        if key is None:
            missing.append(sym)
            continue
        done = {tuple(m) for m in manifest.get(sym, [])}
        todo = [w for w in month_windows(max(start, FIRST_DAY), end) if (w[0].year, w[0].month) not in done]
        if not todo:
            continue
        parts, ok_months = [], []

        def one(window):
            a, b = window
            url = f"{API}/{urllib.parse.quote(key, safe='')}/minutes/5/{b.isoformat()}/{a.isoformat()}"
            return window, parse_candles(_get(url, limiter=limiter))

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(one, w) for w in todo]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    (a, _b), frame = fut.result()
                except SourceError as exc:
                    failed[sym] = str(exc)
                    if "login" in str(exc):
                        raise
                    continue
                parts.append(frame)
                requests += 1
                if _month_end(a.year, a.month) < today:
                    ok_months.append((a.year, a.month))
        frames = [p for p in parts if not p.empty]
        if frames:
            merged = save_merged(folder, sym, pd.concat(frames), compressed=True)
            saved.append(sym)
            log(f"  [{n}/{len(symbols)}] {sym}: {len(todo)} month(s) fetched, cache {merged.index[0].date()} "
                f"to {merged.index[-1].date()}")
        manifest[sym] = sorted(done | set(ok_months))
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)
    return {"saved": saved, "missing": missing, "failed": failed, "requests": requests}
