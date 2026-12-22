"""Walk-forward testing and the edge gate.

For each setup family and side (e.g. ORB long):
1. Every parameter combination is backtested on all days.
2. Walk forward: on each training window, pick the combination with the best t-statistic of
   net R per trade (after costs). If even the best is not positive, sit that window out.
3. Apply the pick to the next, unseen test window. Stitch all test windows together: this
   out-of-sample (OOS) stream is the evidence the gate looks at.
4. The gate asks: enough trades? positive after costs? still positive at the lower end of a
   day-block bootstrap confidence bound, corrected for testing several families at once?
   profitable in most test windows? still positive with 1.5x costs and 2x slippage? and is
   does "pick the best combination" keep making money on unseen halves of the data (probability
   of loss from combinatorially symmetric cross-validation; Bailey, Borwein, Lopez de Prado & Zhu)?
   did your account, with its daily limits, make money? is it still profitable without its 3 best
   days? and, when 1-minute bars are available, after entering 2 minutes late (realism.py)?
"""
from __future__ import annotations

import itertools
import math

import numpy as np
import pandas as pd

from .account import simulate_account
from .engine import Rules
from . import realism
from .priority import allowed as rule_allowed
from .setups import gated_family_sides
from .stats import day_bootstrap, max_drawdown, monthly_monte_carlo, summarize

TRADABLE = "TRADABLE"
PROMISING = "PROMISING"
REJECTED = "REJECTED"
INSUFFICIENT = "INSUFFICIENT_DATA"
BLOCKED = "BLOCKED_BY_COSTS"

VERDICT_TEXT = {
    TRADABLE: "Passed every check on unseen data. Paper trade it first, then trade small.",
    PROMISING: "Positive on unseen data but not proven. Paper trade only and keep collecting data.",
    REJECTED: "Lost money on unseen data after costs. Do not trade it.",
    INSUFFICIENT: "Too few out-of-sample trades to judge. Keep fetching data and re-run.",
    BLOCKED: "Every signal was blocked because costs were too large compared with the money at risk "
             "at your account size and broker. Not tradable as set up.",
}
HURDLE_T = 3.0   # Harvey, Liu & Zhu (2016): new findings should clear t > 3, not t > 2


def make_folds(days: list, train: int, test: int) -> list[tuple[list, list]]:
    folds = []
    start = 0
    while start + train < len(days):
        folds.append((days[start:start + train], days[start + train:start + train + test]))
        start += test
    return folds


def select_config(train: pd.DataFrame, min_trades: int) -> tuple[str | None, dict]:
    if train.empty:
        return None, {"why": "no trades"}
    g = train.groupby("setup_id")["r_net"].agg(["mean", "std", "count"])
    g = g[g["count"] >= min_trades]
    if g.empty:
        return None, {"why": f"no combination had {min_trades}+ training trades"}
    se = g["std"] / np.sqrt(g["count"])
    g = g.assign(t=np.where(se > 0, g["mean"] / se, -np.inf))
    best = g["t"].idxmax()
    info = {"train_mean_r": float(g.loc[best, "mean"]), "train_n": int(g.loc[best, "count"]),
            "train_t": float(g.loc[best, "t"])}
    if g.loc[best, "mean"] <= 0:
        info["why"] = "best combination lost money in training"
        return None, info
    return str(best), info


def walk_forward(trades: pd.DataFrame, days: list, fs: str, wf: dict) -> dict:
    sub = trades[trades["fs"] == fs]
    folds_out, oos_parts = [], []
    for train_days, test_days in make_folds(days, int(wf["train_days"]), int(wf["test_days"])):
        train = sub[sub["date"].isin(set(train_days))]
        chosen, info = select_config(train, int(wf["min_train_trades"]))
        fold = {
            "train_start": str(train_days[0]), "train_end": str(train_days[-1]),
            "test_start": str(test_days[0]), "test_end": str(test_days[-1]),
            "chosen": chosen, **info, "test_n": 0, "test_mean_r": None,
        }
        if chosen is not None:
            test = sub[(sub["setup_id"] == chosen) & (sub["date"].isin(set(test_days)))]
            fold["test_n"] = int(len(test))
            fold["test_mean_r"] = float(test["r_net"].mean()) if len(test) else None
            oos_parts.append(test)
        folds_out.append(fold)
    oos = pd.concat(oos_parts) if oos_parts else sub.iloc[0:0]
    return {"oos": oos.sort_values(["date", "entry_minute", "symbol"]) if not oos.empty else oos,
            "folds": folds_out}


def stress_mean(oos: pd.DataFrame, rules: Rules, gate: dict) -> float:
    if oos.empty:
        return float("nan")
    extra_slip = (oos["notional"] + oos["exit_notional"]) * rules.slip * (float(gate["stress_slippage_mult"]) - 1.0)
    pnl = oos["pnl_gross"] - extra_slip - oos["costs"] * float(gate["stress_cost_mult"])
    return float((pnl / oos["risk_rs"]).mean())


def day_level_t(oos: pd.DataFrame) -> float:
    """t-statistic of the average R per trading day (days are the independent units)."""
    if oos.empty:
        return float("nan")
    daily = oos.groupby("date")["r_net"].mean().to_numpy(dtype=float)
    if len(daily) < 3 or daily.std(ddof=1) == 0:
        return float("nan")
    return float(daily.mean() / (daily.std(ddof=1) / math.sqrt(len(daily))))


# ---- probability of backtest overfitting ---------------------------------------------------

def performance_matrix(trades: pd.DataFrame, days: list, fs: str) -> tuple[np.ndarray, list[str]]:
    """Rows: every trading day. Columns: parameter combinations of one family-side.
    Values: that day's summed net R (0 when the combination did not trade)."""
    sub = trades[trades["fs"] == fs]
    if sub.empty:
        return np.zeros((len(days), 0)), []
    table = sub.pivot_table(index="date", columns="setup_id", values="r_net", aggfunc="sum")
    table = table.reindex(days).fillna(0.0)
    return table.to_numpy(dtype=float), [str(c) for c in table.columns]


def pbo_cscv(matrix: np.ndarray, n_blocks: int | None = None) -> dict | None:
    """Combinatorially symmetric cross-validation (Bailey, Borwein, Lopez de Prado & Zhu).

    Split the days into S blocks; for every way of choosing half the blocks as "in-sample",
    pick the best combination in-sample and see where it ranks on the other half. PBO is the
    share of splits where the in-sample winner lands in the bottom half out-of-sample.
    0 is ideal; 0.5 means picking the best is no better than picking at random.

    The gate uses the same splits' probability of loss: how often the in-sample winner loses money
    on the other half. PBO near 0.5 is normal when every parameter choice works about equally well,
    so it is reported but does not by itself block a setup."""
    t_rows, n_cfg = matrix.shape
    if n_cfg < 2:
        return None
    if n_blocks is None:
        n_blocks = min(16, (t_rows // 4) // 2 * 2)
    if n_blocks < 4:
        return None
    usable = t_rows - t_rows % n_blocks
    m = matrix[t_rows - usable:]
    blocks = np.array_split(np.arange(usable), n_blocks)
    b_sum = np.stack([m[idx].sum(axis=0) for idx in blocks])          # S x N
    b_sq = np.stack([(m[idx] ** 2).sum(axis=0) for idx in blocks])    # S x N
    b_len = np.array([len(idx) for idx in blocks], dtype=float)       # S
    combos = np.array(list(itertools.combinations(range(n_blocks), n_blocks // 2)))
    member = np.zeros((len(combos), n_blocks), dtype=float)
    member[np.arange(len(combos))[:, None], combos] = 1.0

    def sharpe(mask):
        length = mask @ b_len
        mean = (mask @ b_sum) / length[:, None]
        var = (mask @ b_sq) / length[:, None] - mean ** 2
        sd = np.sqrt(np.clip(var, 0, None))
        return np.where(sd > 1e-12, mean / np.where(sd > 1e-12, sd, 1.0), mean)

    is_perf = sharpe(member)
    oos_perf = sharpe(1.0 - member)
    best = is_perf.argmax(axis=1)
    order = oos_perf.argsort(axis=1).argsort(axis=1) + 1                # 1 = worst out-of-sample
    rank = order[np.arange(len(combos)), best]
    omega = rank / (n_cfg + 1.0)
    logits = np.log(omega / (1.0 - omega))
    is_best = is_perf[np.arange(len(combos)), best]
    oos_best = oos_perf[np.arange(len(combos)), best]
    slope = float(np.polyfit(is_best, oos_best, 1)[0]) if np.ptp(is_best) > 0 else float("nan")
    return {"pbo": float(np.mean(logits <= 0)), "p_oos_loss": float(np.mean(oos_best <= 0)),
            "splits": int(len(combos)), "blocks": int(n_blocks), "configs": int(n_cfg),
            "median_logit": float(np.median(logits)), "degradation_slope": slope}


# ---- verdicts ------------------------------------------------------------------------------

def verdict(oos: pd.DataFrame, folds: list, gate: dict, n_tests: int, rules: Rules,
            pbo: dict | None = None, account_pnl: float | None = None, lucky: dict | None = None,
            late: dict | None = None) -> dict:
    """`lucky` (realism.lucky_days) adds the few-lucky-days check. `late` (realism.late_entry) adds the
    late-entry check; a test that could not run counts as not passed (None), so the setup can be
    PROMISING at most."""
    s = summarize(oos)
    out: dict = {"summary": s, "checks": {}, "windows_total": len(folds),
                 "windows_traded": sum(1 for f in folds if f["test_n"]), "pbo": pbo}
    n = s["n"]
    if n == 0:
        losing = [f for f in folds if f.get("why") == "best combination lost money in training"]
        if folds and len(losing) == len(folds):
            out["verdict"] = REJECTED
            out["note"] = "No parameter combination made money after costs in any training window."
        else:
            out["verdict"] = INSUFFICIENT
        return out
    boots = day_bootstrap(oos, int(gate["bootstrap_samples"]), int(gate["seed"]))
    alpha_adj = float(gate["alpha"]) / max(1, n_tests)
    lower = float(np.quantile(boots, alpha_adj))
    ci = [float(np.quantile(boots, 0.025)), float(np.quantile(boots, 0.975))]
    tested = [f for f in folds if f["test_n"]]
    pos_share = float(np.mean([f["test_mean_r"] > 0 for f in tested])) if tested else 0.0
    st = stress_mean(oos, rules, gate)
    pf = s["profit_factor"]
    checks = {
        "enough_trades": n >= int(gate["min_oos_trades"]),
        "positive_after_costs": s["mean_r"] > 0,
        "significant": lower > 0,
        "profit_factor": (pf if math.isfinite(pf) else 99.0) >= float(gate["min_profit_factor"]),
        "consistent_across_windows": pos_share >= float(gate["min_positive_fold_share"]),
        "survives_cost_stress": st > 0,
        "selection_holds_up": pbo is not None and pbo["p_oos_loss"] <= float(gate.get("max_selection_loss", 0.25)),
    }
    if account_pnl is not None:
        checks["account_makes_money"] = account_pnl > 0
    if lucky:
        checks["not_few_lucky_days"] = bool(lucky.get("passes"))
    if late is not None:
        checks["survives_late_entry"] = late.get("passes")   # None: could not be tested
    out.update({
        "checks": checks, "ci95_mean_r": ci, "lower_bound_mean_r": lower, "alpha_adjusted": alpha_adj,
        "positive_window_share": pos_share, "windows_traded": len(tested), "windows_total": len(folds),
        "stress_mean_r": st, "day_t": day_level_t(oos),
    })
    if not checks["enough_trades"]:
        out["verdict"] = REJECTED if (n >= 30 and s["mean_r"] <= 0 and ci[1] < 0) else INSUFFICIENT
    elif not checks["positive_after_costs"]:
        out["verdict"] = REJECTED
    elif all(v is not None and bool(v) for v in checks.values()):
        out["verdict"] = TRADABLE
    else:
        out["verdict"] = PROMISING
    return out


def current_pick(trades: pd.DataFrame, days: list, fs: str, wf: dict) -> tuple[str | None, dict]:
    """The combination to use from today, chosen on the most recent training window."""
    recent = set(days[-int(wf["train_days"]):])
    sub = trades[(trades["fs"] == fs) & (trades["date"].isin(recent))]
    return select_config(sub, int(wf["min_train_trades"]))


# ---- which signals the account takes -------------------------------------------------------------

def _empty_orders() -> pd.DataFrame:
    return pd.DataFrame(columns=["date", "fs", "setup_id", "symbol", "side", "order_minute", "entry_minute",
                                 "exit_minute", "notional", "pnl_net", "rv_rank", "mkt_from_open"])


MIN_RULE_TRADES = 10   # a filtering rule must take at least this many training trades to be picked


def pick_rule(train_trades: pd.DataFrame, train_orders: pd.DataFrame, rules: Rules, cfg: dict) -> tuple[str, dict]:
    """The priority rule whose account replay made the most money on the training days.
    Ties keep the earlier rule in the list ('first' comes first, so a rule must earn its place).
    A rule that takes fewer than MIN_RULE_TRADES training trades cannot be picked: otherwise a rule
    that filters out everything would 'win' with Rs 0 whenever trading lost money."""
    prio = cfg.get("priority", {})
    top = int(prio.get("in_play_top", 10))
    scores: dict = {}
    best, best_pnl = None, -np.inf
    for rule in prio.get("rules", ["first"]):
        t = train_trades[rule_allowed(train_trades, rule, top)] if len(train_trades) else train_trades
        o = train_orders[rule_allowed(train_orders, rule, top)] if len(train_orders) else train_orders
        taken, daily = simulate_account(t, rules, cfg, None, o)
        pnl = float(daily.sum()) if len(daily) else 0.0
        scores[rule] = pnl
        if rule != "first" and len(taken) < MIN_RULE_TRADES:
            continue
        if pnl > best_pnl + 1e-9:
            best, best_pnl = rule, pnl
    return best or "first", scores


def account_replay(trades: pd.DataFrame, orders: pd.DataFrame | None, days: list, fs: str, folds: list,
                   rules: Rules, cfg: dict) -> dict:
    """Out-of-sample account replay twice: with the priority rule picked on each training window,
    and with plain first-come signals. Each fold dict gets its 'rule'."""
    top = int(cfg.get("priority", {}).get("in_play_top", 10))
    sub = trades[trades["fs"] == fs]
    sub_o = orders[orders["fs"] == fs] if orders is not None and len(orders) else _empty_orders()
    ruled_t, ruled_o, first_t, first_o = [], [], [], []
    for fold in folds:
        chosen = fold.get("chosen")
        if chosen is None:
            continue
        train_days = set(_days_between(days, fold["train_start"], fold["train_end"]))
        test_days = set(_days_between(days, fold["test_start"], fold["test_end"]))
        pick = sub["setup_id"] == chosen
        pick_o = sub_o["setup_id"] == chosen
        rule, scores = pick_rule(sub[pick & sub["date"].isin(train_days)], sub_o[pick_o & sub_o["date"].isin(train_days)],
                                 rules, cfg)
        fold["rule"], fold["rule_scores"] = rule, scores
        t = sub[pick & sub["date"].isin(test_days)]
        o = sub_o[pick_o & sub_o["date"].isin(test_days)]
        first_t.append(t)
        first_o.append(o)
        ruled_t.append(t[rule_allowed(t, rule, top)] if len(t) else t)
        ruled_o.append(o[rule_allowed(o, rule, top)] if len(o) else o)
    oos_days = sorted({d for f in folds for d in _days_between(days, f["test_start"], f["test_end"])})

    def run(tp, op):
        t = pd.concat(tp) if tp else sub.iloc[0:0]
        o = pd.concat(op) if op else _empty_orders()
        taken, daily = simulate_account(t, rules, cfg, oos_days, o)
        return taken, daily
    taken, daily = run(ruled_t, ruled_o)
    _, daily_first = run(first_t, first_o)
    return {"taken": taken, "daily": daily, "daily_first": daily_first}


def current_rule(trades: pd.DataFrame, orders: pd.DataFrame | None, days: list, fs: str, pick: str | None,
                 wf: dict, rules: Rules, cfg: dict) -> tuple[str | None, dict]:
    if pick is None:
        return None, {}
    recent = set(days[-int(wf["train_days"]):])
    t = trades[(trades["setup_id"] == pick) & trades["date"].isin(recent)]
    o = (orders[(orders["setup_id"] == pick) & orders["date"].isin(recent)]
         if orders is not None and len(orders) else _empty_orders())
    return pick_rule(t, o, rules, cfg)


def evaluate_all(trades: pd.DataFrame, days: list, cfg: dict, rules: Rules,
                 cost_log: dict | None = None, suite: str = "5m", orders: pd.DataFrame | None = None,
                 late_entry_fn=None, index_days: dict | None = None) -> dict:
    """Gate every family-side. `late_entry_fn(fs, oos)` runs the late-entry test (it needs 1-minute
    bars, so the command line supplies it); `index_days` lets the report split results by NIFTY 50
    up and down days."""
    wf = cfg["walk_forward"] if suite == "5m" else cfg["hourly"]["walk_forward"]
    gate = cfg["gate"]
    real = cfg.get("realism", {})
    k_lucky = int(real.get("lucky_days", 3))
    direction = realism.day_direction(index_days)
    family_sides = gated_family_sides(suite)
    results: dict = {}
    for fs in family_sides:
        blocked = (cost_log or {}).get(fs, [])
        if blocked and (trades.empty or not (trades["fs"] == fs).any()):
            ratio = float(np.median(blocked))
            shown = round(ratio, 1)
            if shown >= 1.0:
                effect = "A trade like that loses money even when it hits a 1R target."
            else:
                effect = (f"A trade like that keeps only {1 - shown:.1f}R when it hits a 1R target, "
                          f"and loses {1 + shown:.1f}R when it is stopped out.")
            results[fs] = {
                "verdict": BLOCKED, "summary": {"n": 0, "days": 0}, "checks": {}, "folds": [],
                "windows_total": 0, "windows_traded": 0, "current_pick": None, "current_pick_info": {},
                "blocked_signals": len(blocked), "median_cost_to_risk": ratio, "pbo": None,
                "note": f"{len(blocked):,} signals blocked. On a typical one, costs were {shown:.1f}x the money at "
                        f"risk (your limit is {rules.max_cost_to_risk:.2f}x). {effect}",
                "account": {"trades_taken": 0, "days": 0, "total_pnl_rs": 0.0, "worst_day_rs": 0.0,
                            "best_day_rs": 0.0, "max_drawdown_rs": 0.0, "month": {}, "daily": {}},
                "oos_trades": trades.iloc[0:0],
            }
            continue
        w = walk_forward(trades, days, fs, wf)
        matrix, _ = performance_matrix(trades, days, fs)
        pbo = pbo_cscv(matrix)
        acct = account_replay(trades, orders, days, fs, w["folds"], rules, cfg)
        daily, taken = acct["daily"], acct["taken"]
        oos = w["oos"]
        has_oos = not oos.empty
        lucky = realism.lucky_days(oos, k_lucky) if has_oos and k_lucky > 0 else None
        late = None
        if (late_entry_fn is not None and has_oos and len(oos) >= int(gate["min_oos_trades"])
                and float(oos["r_net"].mean()) > 0):
            late = late_entry_fn(fs, oos)
        v = verdict(oos, w["folds"], gate, len(family_sides), rules, pbo,
                    account_pnl=float(daily.sum()) if has_oos else None, lucky=lucky, late=late)
        pick, pick_info = current_pick(trades, days, fs, wf)
        rule, rule_scores = current_rule(trades, orders, days, fs, pick, wf, rules, cfg)
        rules_used = [f.get("rule") for f in w["folds"] if f.get("rule")]
        results[fs] = {
            **v,
            "folds": w["folds"],
            "account": {
                "trades_taken": int(len(taken)),
                "days": int(len(daily)),
                "total_pnl_rs": float(daily.sum()) if len(daily) else 0.0,
                "first_come_pnl_rs": float(acct["daily_first"].sum()) if len(acct["daily_first"]) else 0.0,
                "rules_used": {r: rules_used.count(r) for r in sorted(set(rules_used))},
                "worst_day_rs": float(daily.min()) if len(daily) else 0.0,
                "best_day_rs": float(daily.max()) if len(daily) else 0.0,
                "max_drawdown_rs": max_drawdown(daily.to_numpy()) if len(daily) else 0.0,
                "month": monthly_monte_carlo(daily.to_numpy(), seed=int(gate["seed"])) if len(daily) else {},
                "daily": {str(k): float(val) for k, val in daily.items()},
            },
            "current_pick": pick,
            "current_pick_info": pick_info,
            "current_rule": rule,
            "current_rule_scores": rule_scores,
            "realism": {
                "lucky_days": lucky or {},
                "account_lucky_days": realism.account_lucky_days(daily, k_lucky) if has_oos else {},
                "late_entry": late if late is not None else {},
                "regimes": realism.regime_split(oos, direction),
                "slippage": realism.slippage_limit(oos, rules),
            },
            "oos_trades": oos,
        }
        if v["verdict"] in (TRADABLE, PROMISING) and has_oos:
            # kept in gate.json for the forward test's drift check
            results[fs]["oos_r"] = [[str(d), round(float(r), 4)] for d, r in zip(oos["date"], oos["r_net"])]
    base = trades[trades["family"] == "random_baseline"]
    results["random_baseline"] = {"summary": summarize(base), "verdict": "BASELINE"}
    return results


def _days_between(days: list, start: str, end: str) -> list:
    return [d for d in days if start <= str(d) <= end]
