"""Configuration defaults, loading, validation and workspace paths."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    # Account
    "capital": 2000,                 # rupees you are willing to put in the trading account
    "broker": "groww",               # groww | dhan | zerodha | custom
    "leverage": 1.0,                 # 1 = no intraday leverage (recommended for small accounts)
    # Per-trade and per-day risk rules
    "risk_per_trade_pct": 1.0,       # max loss at the stop, as % of capital (before costs)
    "max_trades_per_day": 2,
    "daily_loss_limit_pct": 2.0,     # stop trading for the day once realized loss reaches this
    "max_consecutive_losses": 2,     # stop trading for the day after this many losses in a row
    "max_cost_to_risk": 0.25,        # skip a trade if round-trip costs exceed 25% of the money at risk
    "min_stop_pct": 0.10,            # ignore setups whose stop is closer than 0.10% of price
    # Execution assumptions
    "slippage_bps": 2.0,             # adverse slippage per market fill, in basis points (0.02%)
    "first_entry_time": "09:30",
    "last_entry_time": "14:30",
    # NIFTY 50 stocks are in NSE's closing auction since 3 Aug 2026: continuous trading ends 15:15
    # and brokers auto square-off from 15:05 (Groww). Exit well before that.
    "square_off_time": "15:00",
    # Universe and data
    "universe": "nifty50",           # nifty50 | nifty100 | list of NSE symbols
    "point_in_time_universe": True,  # backtests trade only stocks that were in the NIFTY 50 that day
    "data_source": "upstox",         # upstox (about 5 years of 5-minute bars) | yahoo (about 60 days)
    "history_start": "2022-01-01",   # first day to download from Upstox (it has nothing earlier)
    "max_price": None,               # optional extra cap on share price, in rupees
    # Workflow
    "mode": "paper",                 # paper | live
    "allow_promising_in_paper": True,
    "walk_forward": {"train_days": 30, "test_days": 5, "min_train_trades": 30},
    "gate": {
        "min_oos_trades": 100,
        "alpha": 0.05,
        "min_profit_factor": 1.10,
        "min_positive_fold_share": 0.6,
        "stress_cost_mult": 1.5,
        "stress_slippage_mult": 2.0,
        "max_selection_loss": 0.25,  # in-sample winner may lose out-of-sample in at most 25% of CSCV splits
        "bootstrap_samples": 4000,
        "seed": 7,
    },
    # The hourly suite tests first-hour setups on about 3 years of hourly bars.
    "hourly": {
        "enabled": True,
        "first_entry_time": "10:15",
        "last_entry_time": "13:15",
        "square_off_time": "14:15",  # exit at the open of the 14:15 bar (hourly bars cannot exit at 15:00)
        "walk_forward": {"train_days": 120, "test_days": 20, "min_train_trades": 40},
    },
    # Armour: rules that protect the account. They apply in backtests and live alike.
    "armour": {
        "market_stress_pct": 2.0,        # no new entries while NIFTY 50 is 2% or more from yesterday's close
        "skip_results_days": True,       # skip a stock on its results day and the next trading day
        "cooldown_after_loss_min": 30,   # wait this long after a losing exit before the next entry
        "weekly_loss_limit_pct": 5.0,    # halt until next week after losing this much in a week
        "monthly_loss_limit_pct": 10.0,  # halt until next month, and re-run the backtest
        "max_losing_days_in_row": 3,     # halt for the next trading day after this many red days
        "max_rule_breaks_7d": 1,         # halt for 7 days if more rule breaks than this
        "max_data_lag_min": 3.0,         # block tickets if the feed's newest bar is this far behind the current bar
        "min_minutes_before_cutoff": 5,  # square-off must be this far before the broker's cutoff
    },
    # Which signals the account takes when there are more than it can trade. The rule is picked
    # walk-forward from these (on training days only) and tested on the unseen days that follow.
    "priority": {
        "rules": ["first", "in_play", "with_market", "in_play_with_market"],
        "in_play_top": 10,               # "in play" = among today's 10 most unusual opening volumes
    },
    # Tests that match how you trade (realism.py). They can only make the gate stricter.
    "realism": {
        "lucky_days": 3,                 # must stay profitable without its 3 best days
        "late_entry": True,              # re-test entries 1 and 2 minutes late on 1-minute bars
        "late_entry_minutes": [1, 2],    # the gate uses the longest delay
        "late_entry_sample": 300,        # out-of-sample trades per setup re-run on 1-minute bars
    },
    # Forward test and drift kill switch (forward.py): after each session the locked-in setups are
    # run on that day's bars; a setup whose forward results fall below the backtest's range is
    # suspended until they recover.
    "forward": {"min_trades": 20, "min_days": 10, "suspend_p": 0.05, "warn_p": 0.20},
    "readiness": {"min_paper_trades": 30, "min_paper_days": 10, "min_price_checks": 10},
    # Phone alerts. ntfy needs no account: install the ntfy app and subscribe to your topic.
    "alerts": {"ntfy_topic": "", "ntfy_server": "https://ntfy.sh",
               "telegram_bot_token": "", "telegram_chat_id": "", "on_signal": True, "on_halt": True,
               "daily_summary": True},
    "custom_fees": {"pct": 0.03, "cap": 20.0, "min_fee": 0.0, "min_fee_pct_cap": None, "amc_annual": 0.0,
                    "auto_square_off": "15:05", "auto_square_off_charge": 59.0},
}


PRIORITY_RULES = ("first", "in_play", "with_market", "in_play_with_market")


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def hhmm_to_min(text: str) -> int:
    try:
        hh, mm = str(text).strip().split(":")
        hh_i, mm_i = int(hh), int(mm)
    except ValueError as exc:  # pragma: no cover - message path
        raise ValueError(f"time '{text}' must look like HH:MM") from exc
    if not (0 <= hh_i < 24 and 0 <= mm_i < 60):
        raise ValueError(f"time '{text}' is not a valid clock time")
    return hh_i * 60 + mm_i


def validate(cfg: dict) -> dict:
    errors: list[str] = []
    from .costs import PRESETS, fees_from_config  # local import avoids a cycle

    if not isinstance(cfg.get("capital"), (int, float)) or cfg["capital"] <= 0:
        errors.append("capital must be a positive number of rupees")
    if cfg.get("broker") not in list(PRESETS) + ["custom"]:
        errors.append(f"broker must be one of {sorted(list(PRESETS) + ['custom'])}")
    lev = cfg.get("leverage")
    if not isinstance(lev, (int, float)) or not 1.0 <= lev <= 5.0:
        errors.append("leverage must be between 1 and 5 (1 means no borrowed money)")
    risk = cfg.get("risk_per_trade_pct")
    if not isinstance(risk, (int, float)) or not 0.1 <= risk <= 5.0:
        errors.append("risk_per_trade_pct must be between 0.1 and 5")
    if int(cfg.get("max_trades_per_day", 0)) < 1:
        errors.append("max_trades_per_day must be at least 1")
    if cfg.get("mode") not in ("paper", "live"):
        errors.append("mode must be 'paper' or 'live'")
    try:
        first = hhmm_to_min(cfg["first_entry_time"])
        last = hhmm_to_min(cfg["last_entry_time"])
        square = hhmm_to_min(cfg["square_off_time"])
        if not 9 * 60 + 15 <= first < last < square <= 15 * 60 + 25:
            errors.append("times must satisfy 09:15 <= first_entry < last_entry < square_off <= 15:25")
        if not errors and cfg.get("broker") in list(PRESETS) + ["custom"]:
            fees = fees_from_config(cfg)
            cutoff = hhmm_to_min(fees.auto_square_off)
            margin = int(cfg.get("armour", {}).get("min_minutes_before_cutoff", 5))
            if square > cutoff - margin:
                errors.append(
                    f"square_off_time {cfg['square_off_time']} is too close to {fees.name}'s auto square-off "
                    f"({fees.auto_square_off}, Rs {fees.auto_square_off_charge:.0f} per position). Use "
                    f"{(cutoff - margin) // 60:02d}:{(cutoff - margin) % 60:02d} or earlier.")
        hourly = cfg.get("hourly", {})
        h_first, h_last, h_sq = (hhmm_to_min(hourly[k]) for k in ("first_entry_time", "last_entry_time", "square_off_time"))
        if not 10 * 60 + 15 <= h_first <= h_last < h_sq <= 14 * 60 + 15:
            errors.append("hourly times must satisfy 10:15 <= first_entry <= last_entry < square_off <= 14:15")
    except (KeyError, ValueError) as exc:
        errors.append(str(exc))
    wf = cfg.get("walk_forward", {})
    if int(wf.get("train_days", 0)) < 10 or int(wf.get("test_days", 0)) < 1:
        errors.append("walk_forward needs train_days >= 10 and test_days >= 1")
    if not 0 < float(cfg.get("gate", {}).get("max_selection_loss", 0.25)) <= 1:
        errors.append("gate.max_selection_loss must be between 0 and 1")
    if cfg.get("data_source") not in ("upstox", "yahoo"):
        errors.append("data_source must be 'upstox' or 'yahoo'")
    real = cfg.get("realism", {})
    delays = real.get("late_entry_minutes", [1, 2])
    if (not isinstance(delays, list) or not delays
            or not all(isinstance(d, int) and 1 <= d <= 10 for d in delays)):
        errors.append("realism.late_entry_minutes must be a list of whole minutes between 1 and 10")
    if int(real.get("lucky_days", 3)) < 0 or int(real.get("late_entry_sample", 300)) < 20:
        errors.append("realism.lucky_days must be 0 or more and realism.late_entry_sample at least 20")
    fwd = cfg.get("forward", {})
    if not 0 < float(fwd.get("suspend_p", 0.05)) < float(fwd.get("warn_p", 0.20)) < 1:
        errors.append("forward needs 0 < suspend_p < warn_p < 1")
    unknown = set(cfg.get("priority", {}).get("rules", [])) - set(PRIORITY_RULES)
    if unknown or not cfg.get("priority", {}).get("rules"):
        errors.append(f"priority.rules must be a non-empty list drawn from {list(PRIORITY_RULES)}")
    if errors:
        raise ValueError("Config problems:\n  - " + "\n  - ".join(errors))
    return cfg


class Workspace:
    """All files the toolkit reads and writes live under one folder."""

    def __init__(self, root: Path | str | None = None):
        if root is None:
            root = os.environ.get("NDT_HOME") or (Path.cwd() / "ndt_workspace")
        self.root = Path(root).expanduser().resolve()

    @property
    def config_path(self) -> Path:
        return self.root / "config.json"

    @property
    def data_dir(self) -> Path:
        return self.root / "data" / "5m"

    def data_dir_for(self, interval: str, source: str = "yahoo") -> Path:
        """Yahoo bars live in data/5m and data/1h; Upstox 5-minute history in data/upstox_5m."""
        return self.root / "data" / (interval if source == "yahoo" else f"{source}_{interval}")

    @property
    def dashboard_path(self) -> Path:
        return self.root / "dashboard.html"

    @property
    def upstox_master_path(self) -> Path:
        return self.root / "upstox_instruments.json"

    @property
    def reports_dir(self) -> Path:
        return self.root / "reports"

    @property
    def gate_path(self) -> Path:
        return self.root / "gate.json"

    def gate_path_for(self, suite: str) -> Path:
        return self.gate_path if suite == "5m" else self.root / f"gate_{suite}.json"

    @property
    def candidates_path(self) -> Path:
        return self.root / "candidates.json"

    @property
    def journal_path(self) -> Path:
        return self.root / "journal.csv"

    @property
    def halt_path(self) -> Path:
        return self.root / "halt.json"

    @property
    def events_path(self) -> Path:
        return self.root / "events.json"

    @property
    def forward_path(self) -> Path:
        return self.root / "forward.csv"

    @property
    def drift_path(self) -> Path:
        return self.root / "drift.json"

    def minute_dir(self, symbol: str) -> Path:
        from .data import _safe_name   # local import avoids a cycle
        return self.root / "data" / "upstox_1m" / _safe_name(symbol)

    def universe_cache(self, name: str) -> Path:
        return self.root / f"universe_{name}.json"

    def ensure(self) -> "Workspace":
        for path in (self.root, self.data_dir, self.data_dir_for("1h"), self.data_dir_for("5m", "upstox"),
                     self.reports_dir):
            path.mkdir(parents=True, exist_ok=True)
        return self


def load_config(ws: Workspace) -> dict:
    user: dict = {}
    if ws.config_path.exists():
        with open(ws.config_path, encoding="utf-8") as fh:
            user = json.load(fh)
    return validate(deep_merge(DEFAULTS, user))


def save_config(ws: Workspace, overrides: dict) -> dict:
    ws.ensure()
    current: dict = {}
    if ws.config_path.exists():
        with open(ws.config_path, encoding="utf-8") as fh:
            current = json.load(fh)
    merged_user = deep_merge(current, overrides)
    cfg = validate(deep_merge(DEFAULTS, merged_user))
    with open(ws.config_path, "w", encoding="utf-8") as fh:
        json.dump(merged_user, fh, indent=2)
    return cfg
