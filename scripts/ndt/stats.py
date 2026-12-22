"""Trade statistics, day-block bootstrap and simple Monte Carlo."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def profit_factor(pnl: np.ndarray) -> float:
    pos = float(pnl[pnl > 0].sum())
    neg = float(-pnl[pnl < 0].sum())
    if neg == 0:
        return float("inf") if pos > 0 else float("nan")
    return pos / neg


def summarize(tr: pd.DataFrame) -> dict:
    n = int(len(tr))
    if n == 0:
        return {"n": 0, "days": 0}
    r = tr["r_net"].to_numpy(dtype=float)
    std = float(r.std(ddof=1)) if n > 1 else float("nan")
    t_stat = float(r.mean() / (std / math.sqrt(n))) if n > 1 and std > 0 else float("nan")
    return {
        "n": n,
        "days": int(tr["date"].nunique()),
        "mean_r": float(r.mean()),
        "median_r": float(np.median(r)),
        "std_r": std,
        "t_stat": t_stat,
        "win_rate": float((tr["pnl_net"] > 0).mean()),
        "profit_factor": profit_factor(tr["pnl_net"].to_numpy(dtype=float)),
        "mean_r_gross": float(tr["r_gross"].mean()),
        "mean_cost_r": float(tr["cost_r"].mean()),
        "mean_cost_rs": float(tr["costs"].mean()),
        "mean_risk_rs": float(tr["risk_rs"].mean()),
        "mean_pnl_rs": float(tr["pnl_net"].mean()),
        "total_pnl_rs": float(tr["pnl_net"].sum()),
        "exit_mix": {k: float(v) for k, v in tr["reason"].value_counts(normalize=True).items()},
    }


def day_bootstrap(tr: pd.DataFrame, n_boot: int, seed: int, column: str = "r_net") -> np.ndarray:
    """Bootstrap the mean per trade by resampling whole trading days.

    Trades on the same day move together (one market, one mood), so resampling days rather than
    single trades gives honest, wider confidence intervals.
    """
    g = tr.groupby("date")[column].agg(["sum", "count"])
    sums = g["sum"].to_numpy(dtype=float)
    counts = g["count"].to_numpy(dtype=float)
    if len(sums) == 0:
        return np.array([])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(sums), size=(n_boot, len(sums)))
    return sums[idx].sum(axis=1) / counts[idx].sum(axis=1)


def max_drawdown(pnl_series: np.ndarray) -> float:
    if len(pnl_series) == 0:
        return 0.0
    equity = np.cumsum(pnl_series)
    peak = np.maximum.accumulate(np.concatenate([[0.0], equity]))[1:]
    return float((equity - peak).min())


def monthly_monte_carlo(daily_pnl: np.ndarray, n_sims: int = 10000, days: int = 21, seed: int = 11) -> dict:
    """Resample trading days to see the spread of one month's results for your account."""
    if len(daily_pnl) == 0:
        return {}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(daily_pnl), size=(n_sims, days))
    sims = daily_pnl[idx].sum(axis=1)
    q = np.quantile(sims, [0.05, 0.25, 0.5, 0.75, 0.95])
    return {
        "p05": float(q[0]), "p25": float(q[1]), "median": float(q[2]), "p75": float(q[3]),
        "p95": float(q[4]), "mean": float(sims.mean()), "p_loss": float((sims < 0).mean()),
        "days": days, "sims": n_sims,
    }
