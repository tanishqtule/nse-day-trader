"""Point-in-time NIFTY 50 membership, so backtests only trade stocks that were in the index that day.

Testing today's NIFTY 50 list on past years adds survivorship bias: stocks join the index after
they have risen, and the ones that fell out are missing. This table rebuilds the list for any day
since January 2022 by undoing each change, newest first.

Changes (effective date = first trading day in the index; sources: NSE Indices press releases as
summarised on Wikipedia's NIFTY 50 page, and the 10 Aug 2026 release for BSE/Wipro), checked
27 Oct 2026:

    31 Mar 2022  + Apollo Hospitals            - Indian Oil
    30 Sep 2022  + Adani Enterprises           - Shree Cement
    13 Jul 2023  + LTIMindtree                 - HDFC Ltd (merged into HDFC Bank)
    28 Mar 2024  + Shriram Finance             - UPL
    30 Sep 2024  + Bharat Electronics, Trent   - Divi's Laboratories, LTIMindtree
    28 Mar 2025  + Jio Financial, Eternal      - BPCL, Britannia
    30 Sep 2025  + IndiGo, Max Healthcare      - Hero MotoCorp, IndusInd Bank
    30 Sep 2026  + BSE                         - Wipro

Temporary demerger entries (Jio Financial in July-August 2023, the Tata Motors commercial-vehicle
business in October-November 2025) are left out: they were placeholders, not index selections.
Symbols are today's trading symbols (LTIMindtree trades as LTM, Tata Motors as TMPV, Zomato as
ETERNAL). HDFC Ltd's prices are no longer served by any free source, so the index has 49 tradable
members before 13 Jul 2023 in these tests.
"""
from __future__ import annotations

import datetime as dt

LIST_DATE = dt.date(2026, 10, 26)
CHANGES: list[tuple[dt.date, tuple[str, ...], tuple[str, ...]]] = [
    (dt.date(2022, 3, 31), ("APOLLOHOSP",), ("IOC",)),
    (dt.date(2022, 9, 30), ("ADANIENT",), ("SHREECEM",)),
    (dt.date(2023, 7, 13), ("LTM",), ("HDFC",)),
    (dt.date(2024, 3, 28), ("SHRIRAMFIN",), ("UPL",)),
    (dt.date(2024, 9, 30), ("BEL", "TRENT"), ("DIVISLAB", "LTM")),
    (dt.date(2025, 3, 28), ("JIOFIN", "ETERNAL"), ("BPCL", "BRITANNIA")),
    (dt.date(2025, 9, 30), ("INDIGO", "MAXHEALTH"), ("HEROMOTOCO", "INDUSINDBK")),
    (dt.date(2026, 9, 30), ("BSE",), ("WIPRO",)),
]
UNAVAILABLE = {"HDFC"}   # delisted; no free intraday history


class Membership:
    """Who was in the NIFTY 50 on a given day.

    `base` is the list on `as_of` (the built-in list matching the change table). Days after
    `as_of` use `latest` (today's downloaded list) when given. If `latest` differs from `base`, the
    index changed after this table was written: `stale` is set so the caller can warn."""

    def __init__(self, base: list[str], as_of: dt.date = LIST_DATE, changes=CHANGES,
                 latest: list[str] | None = None):
        self.base = {s.upper() for s in base}
        self.latest = {s.upper() for s in latest} if latest else set(self.base)
        self.as_of = as_of
        self.changes = sorted(changes, key=lambda c: c[0])
        self.stale = self.latest != self.base
        self._cache: dict[dt.date, frozenset] = {}

    def members_on(self, day: dt.date) -> frozenset:
        if day in self._cache:
            return self._cache[day]
        if day > self.as_of:
            out = frozenset(self.latest)
        else:
            members = set(self.base)
            for eff, added, removed in reversed(self.changes):
                if day < eff <= self.as_of:
                    members -= set(added)
                    members |= set(removed)
            out = frozenset(members)
        self._cache[day] = out
        return out

    def all_since(self, start: dt.date) -> list[str]:
        """Every symbol that was a member on any day from `start` to today."""
        out = set(self.base) | set(self.latest)
        for eff, _added, removed in self.changes:
            if start < eff <= self.as_of:
                out |= set(removed)
        return sorted(out)

    def is_member(self, symbol: str, day: dt.date) -> bool:
        return symbol.upper() in self.members_on(day)


def for_config(cfg: dict, latest: list[str] | None = None) -> Membership | None:
    """Point-in-time membership applies to the built-in NIFTY 50 universe only."""
    if cfg.get("universe", "nifty50") != "nifty50" or not cfg.get("point_in_time_universe", True):
        return None
    from .universe import NIFTY50_FALLBACK
    return Membership(NIFTY50_FALLBACK, latest=latest)
