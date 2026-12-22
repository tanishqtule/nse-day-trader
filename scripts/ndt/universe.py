"""Which stocks to study: index constituents from niftyindices.com, or your own list."""
from __future__ import annotations

import csv
import io
import json
import time
import urllib.request

from .config import Workspace

# Official NIFTY 50 constituents downloaded from niftyindices.com on 2026-10-26.
# Used only when the live list cannot be downloaded. Index membership changes twice a year.
NIFTY50_FALLBACK_DATE = "2026-10-26"
NIFTY50_FALLBACK = [
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BAJAJ-AUTO", "BAJAJFINSV",
    "BAJFINANCE", "BEL", "BHARTIARTL", "BSE", "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT",
    "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HINDALCO", "HINDUNILVR", "ICICIBANK",
    "INDIGO", "INFY", "ITC", "JIOFIN", "JSWSTEEL", "KOTAKBANK", "LT", "M&M", "MARUTI", "MAXHEALTH",
    "NESTLEIND", "NTPC", "ONGC", "POWERGRID", "RELIANCE", "SBILIFE", "SBIN", "SHRIRAMFIN",
    "SUNPHARMA", "TATACONSUM", "TATASTEEL", "TCS", "TECHM", "TITAN", "TMPV", "TRENT", "ULTRACEMCO",
]

SOURCES = {
    "nifty50": [
        "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
        "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
    ],
    "nifty100": [
        "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
        "https://nsearchives.nseindia.com/content/indices/ind_nifty100list.csv",
    ],
}
MAX_AGE_DAYS = 30


def _download(url: str) -> list[str]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (ndt research tool)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    symbols = [r["Symbol"].strip().upper() for r in rows if r.get("Symbol")]
    if len(symbols) < 20:
        raise ValueError("constituent list looked incomplete")
    return symbols


def resolve(cfg: dict, ws: Workspace, refresh: bool = False, log=print) -> list[str]:
    choice = cfg.get("universe", "nifty50")
    if isinstance(choice, list):
        return [s.strip().upper() for s in choice if s.strip()]
    if choice not in SOURCES:
        raise ValueError(f"universe must be one of {sorted(SOURCES)} or a list of symbols")
    cache = ws.universe_cache(choice)
    if cache.exists() and not refresh:
        with open(cache, encoding="utf-8") as fh:
            saved = json.load(fh)
        if time.time() - saved.get("fetched_at", 0) < MAX_AGE_DAYS * 86400:
            return saved["symbols"]
    for url in SOURCES[choice]:
        try:
            symbols = _download(url)
            ws.ensure()
            with open(cache, "w", encoding="utf-8") as fh:
                json.dump({"fetched_at": time.time(), "source": url, "symbols": symbols}, fh, indent=1)
            return symbols
        except Exception as exc:  # network and parsing errors
            log(f"  could not download {choice} list from {url}: {exc}")
    if cache.exists():
        with open(cache, encoding="utf-8") as fh:
            log("  using the previously saved list")
            return json.load(fh)["symbols"]
    if choice == "nifty50":
        log(f"  using the built-in NIFTY 50 list from {NIFTY50_FALLBACK_DATE}")
        return list(NIFTY50_FALLBACK)
    raise SystemExit(f"Could not get the {choice} list. Put your own symbol list in config.json 'universe'.")
