"""Price data: download from Yahoo Finance, clean, cache, and import your own CSVs.

Yahoo's 5-minute history only goes back about 60 days; hourly history goes back about three
years. Every `fetch` merges new bars into the local cache, so if you fetch regularly your own
history keeps growing past those limits. Yahoo's chart data is unofficial and can be delayed or
patchy: always check prices against your broker before acting.

Since 3 Aug 2026, NSE's F&O stocks (including all NIFTY 50 stocks) end continuous trading at
15:15 and close in an auction. Yahoo's bars after 15:15 for those stocks are auction prints, not
tradable prices, which is one reason positions are squared off earlier.
"""
from __future__ import annotations

import time as _time
from pathlib import Path

import numpy as np
import pandas as pd

IST = "Asia/Kolkata"
OPEN_MIN = 9 * 60 + 15
CLOSE_MIN = 15 * 60 + 30
BAR_MIN = 5
COLUMNS = ["open", "high", "low", "close", "volume"]
INDEX_SYMBOL = "^NSEI"   # NIFTY 50 index, used by the market-stress filter


def to_yahoo(symbol: str) -> str:
    s = symbol.strip().upper()
    if s.startswith("^"):
        return s
    return s if s.endswith((".NS", ".BO")) else s + ".NS"


def from_yahoo(ysym: str) -> str:
    return ysym[:-3] if ysym.upper().endswith(".NS") else ysym


def _safe_name(symbol: str) -> str:
    return symbol.upper().replace("&", "_and_").replace("/", "_").replace("^", "IDX_")


def normalize(df: pd.DataFrame) -> pd.DataFrame:
    """Lower-case OHLCV columns, IST index, regular-session bars only, sane highs/lows."""
    if df is None or df.empty:
        return pd.DataFrame(columns=COLUMNS)
    rename = {}
    for col in df.columns:
        key = str(col).strip().lower()
        if key in COLUMNS:
            rename[col] = key
    out = df.rename(columns=rename)
    missing = [c for c in COLUMNS if c not in out.columns]
    if missing:
        raise ValueError(f"price data is missing columns: {missing}")
    out = out[COLUMNS].apply(pd.to_numeric, errors="coerce")
    idx = pd.DatetimeIndex(out.index)
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    out.index = idx
    out = out.dropna(subset=["open", "high", "low", "close"])
    out = out[(out[["open", "high", "low", "close"]] > 0).all(axis=1)]
    out = out[~out.index.duplicated(keep="last")].sort_index()
    minutes = out.index.hour * 60 + out.index.minute
    out = out[(minutes >= OPEN_MIN) & (minutes < CLOSE_MIN)]
    prices = out[["open", "high", "low", "close"]]
    out = out.assign(
        high=prices.max(axis=1),   # also repairs bars whose high and low were swapped
        low=prices.min(axis=1),
        volume=out["volume"].fillna(0.0).clip(lower=0.0),
    )
    return out


def _extract(frame: pd.DataFrame, ysym: str) -> pd.DataFrame | None:
    if frame is None or frame.empty:
        return None
    if isinstance(frame.columns, pd.MultiIndex):
        lvl0 = set(map(str, frame.columns.get_level_values(0)))
        lvl1 = set(map(str, frame.columns.get_level_values(1)))
        if ysym in lvl0:
            sub = frame[ysym]
        elif ysym in lvl1:
            sub = frame.xs(ysym, axis=1, level=1)
        else:
            return None
    else:
        sub = frame
    sub = sub.dropna(how="all")
    if sub.empty:
        return None
    return normalize(sub)


def fetch(symbols: list[str], period: str = "60d", interval: str = "5m",
          batch_size: int = 15, retries: int = 3, pause: float = 2.0,
          log=print) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Download bars for NSE symbols. Returns ({symbol: frame}, [symbols with no data])."""
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise SystemExit("yfinance is not installed. Run: pip install yfinance") from exc

    got: dict[str, pd.DataFrame] = {}
    for start in range(0, len(symbols), batch_size):
        batch = symbols[start:start + batch_size]
        ysyms = [to_yahoo(s) for s in batch]
        frame = None
        for attempt in range(1, retries + 1):
            try:
                frame = yf.download(
                    tickers=ysyms, period=period, interval=interval, group_by="ticker",
                    auto_adjust=False, threads=True, progress=False,
                )
                break
            except Exception as exc:  # network errors vary by version
                log(f"  download attempt {attempt} failed: {exc}")
                _time.sleep(pause * attempt)
        for sym, ysym in zip(batch, ysyms):
            sub = _extract(frame, ysym)
            if sub is not None and not sub.empty:
                got[sym] = sub
        if start + batch_size < len(symbols):
            _time.sleep(pause)
    missing = [s for s in symbols if s not in got]
    return got, missing


def cache_file(data_dir: Path, symbol: str, compressed: bool | None = None) -> Path:
    """The cache file for a symbol. Long histories are stored gzip-compressed (.csv.gz)."""
    plain = Path(data_dir) / f"{_safe_name(symbol)}.csv"
    gz = plain.with_name(plain.name + ".gz")
    if compressed is None:
        return gz if gz.exists() else plain
    return gz if compressed else plain


def load_cached(data_dir: Path, symbol: str) -> pd.DataFrame | None:
    path = cache_file(data_dir, symbol)
    if not path.exists():
        return None
    raw = pd.read_csv(path)
    if raw.empty:
        return None
    idx = pd.to_datetime(raw["datetime"], utc=True).dt.tz_convert(IST)
    frame = raw.drop(columns=["datetime"]).set_index(pd.DatetimeIndex(idx))
    return normalize(frame)


def save_merged(data_dir: Path, symbol: str, new: pd.DataFrame, compressed: bool | None = None) -> pd.DataFrame:
    """Merge new bars into the cache. New bars win where timestamps overlap."""
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    old = load_cached(data_dir, symbol)
    merged = new if old is None else pd.concat([old, new])
    merged = merged[~merged.index.duplicated(keep="last")].sort_index()
    stamps = merged.index.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%S+00:00")
    out = merged.reset_index(drop=True)
    out[["open", "high", "low", "close"]] = out[["open", "high", "low", "close"]].round(4)
    out["volume"] = out["volume"].round().astype("int64")
    out.insert(0, "datetime", stamps)
    target = cache_file(data_dir, symbol, compressed)
    out.to_csv(target, index=False, encoding="utf-8")
    other = cache_file(data_dir, symbol, not target.name.endswith(".gz"))
    if other.exists() and other != target:
        other.unlink()   # one cache file per symbol
    return merged


def import_csv(path: Path | str) -> pd.DataFrame:
    """Read your own 5-minute CSV (e.g. exported from your broker or TradingView).

    Accepted layouts: a 'datetime' / 'timestamp' / 'date' column holding date and time, or
    separate 'date' and 'time' columns, plus open, high, low, close, volume. Times without a
    timezone are treated as IST. Unix-second timestamps are treated as UTC.
    """
    raw = pd.read_csv(path)
    cols = {c.lower().strip(): c for c in raw.columns}
    if "date" in cols and "time" in cols:
        stamp = pd.to_datetime(raw[cols["date"]].astype(str) + " " + raw[cols["time"]].astype(str))
    else:
        key = next((cols[k] for k in ("datetime", "timestamp", "time", "date") if k in cols), None)
        if key is None:
            raise ValueError("CSV needs a datetime/timestamp column, or date and time columns")
        series = raw[key]
        if np.issubdtype(series.dtype, np.number):
            stamp = pd.to_datetime(series, unit="s", utc=True)
        else:
            stamp = pd.to_datetime(series)
    frame = raw.rename(columns={cols[c]: c for c in cols if c in COLUMNS})
    if "volume" not in frame.columns:
        frame["volume"] = 0.0
    frame = frame[[c for c in COLUMNS]].set_index(pd.DatetimeIndex(stamp))
    return normalize(frame)


def latest_completed(frame: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    """Drop a bar that is still forming at `now` (bars are labelled by their start time)."""
    if frame.empty:
        return frame
    ends = frame.index + pd.Timedelta(minutes=BAR_MIN)
    return frame[ends <= now]
