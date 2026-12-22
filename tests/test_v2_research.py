"""Tests for the v2 research features: overfitting test, stocks in play, stop orders, hourly suite."""
import dataclasses
import datetime as dt
import unittest

import numpy as np
import pandas as pd

import helpers
from helpers import make_day
from synth import business_days, make_symbol
from ndt.bars import rank_relative_volume, split_days
from ndt.engine import Filters, backtest, simulate_trade, stop_entry_fill
from ndt.setups import (Setup, Signal, build_grid, entry_window_ok, fh_momentum_trigger, orb_trigger,
                        signals_for_day, sip_trigger)
from ndt.validate import pbo_cscv


class PboTests(unittest.TestCase):
    def test_pure_noise_is_a_coin_flip_on_average(self):
        # PBO for one noise dataset varies a lot (roughly 0.15-0.85); its average is about 0.5.
        res = [pbo_cscv(np.random.default_rng(seed).normal(0, 1, size=(240, 12))) for seed in range(20)]
        self.assertGreater(np.mean([r["pbo"] for r in res]), 0.35)
        self.assertLess(np.mean([r["pbo"] for r in res]), 0.65)
        self.assertGreater(np.mean([r["p_oos_loss"] for r in res]), 0.35)

    def test_equally_good_parameters_do_not_count_as_overfit(self):
        # Every combination has the same real edge: PBO sits near 0.5, but the winner never loses.
        res = pbo_cscv(np.random.default_rng(4).normal(0.3, 1, size=(240, 12)))
        self.assertLess(res["p_oos_loss"], 0.05)

    def test_one_real_edge_is_found_reliably(self):
        rng = np.random.default_rng(2)
        m = rng.normal(0, 1, size=(240, 12))
        m[:, 5] += 0.6
        res = pbo_cscv(m)
        self.assertLess(res["pbo"], 0.1)
        self.assertLess(res["p_oos_loss"], 0.05)

    def test_needs_two_configs_and_enough_rows(self):
        self.assertIsNone(pbo_cscv(np.zeros((100, 1))))
        self.assertIsNone(pbo_cscv(np.zeros((10, 4))))


def bars(rows, start=9 * 60 + 15, step=5):
    o, h, l, c = (np.array(x, dtype=float) for x in zip(*rows))
    day = make_day(c, opens=o, highs=h, lows=l, start_min=start)
    if step != 5:
        day = dataclasses.replace(day, minute=start + step * np.arange(len(c), dtype=np.int64), bar_min=step)
    return day


class StopOrderTests(unittest.TestCase):
    def setUp(self):
        self.rules = helpers.rules(capital=20000, broker="dhan")

    def test_fills_at_trigger_or_worse_gap_open(self):
        day = bars([(100, 101, 99.5, 100.8), (100.8, 100.9, 100.3, 100.5), (100.6, 101.4, 100.5, 101.2)] + [(101, 101.2, 100.9, 101)] * 60)
        sig = Signal(0, "long", float("nan"), 0.0, entry_mode="stop", entry_level=101.0, stop_dist=0.5, entry_until_idx=30)
        j, px = stop_entry_fill(day, sig, dataclasses.replace(self.rules, slip=0.0))
        self.assertEqual((j, px), (2, 101.0))
        gap = bars([(100, 101, 99.5, 100.8), (101.6, 101.8, 101.5, 101.7)] + [(101.7, 101.8, 101.6, 101.7)] * 60)
        j, px = stop_entry_fill(gap, sig, dataclasses.replace(self.rules, slip=0.0))
        self.assertEqual((j, px), (1, 101.6))

    def test_unfilled_order_expires(self):
        day = bars([(100, 101, 99.5, 100.8)] + [(100.5, 100.9, 100.2, 100.5)] * 60)
        sig = Signal(0, "long", float("nan"), 0.0, entry_mode="stop", entry_level=101.0, stop_dist=0.5, entry_until_idx=20)
        self.assertIsNone(stop_entry_fill(day, sig, self.rules))

    def test_stop_inside_fill_bar_counts_as_a_loss(self):
        day = bars([(100, 101, 99.5, 100.8), (100.8, 101.5, 100.2, 100.4)] + [(100.4, 100.6, 100.3, 100.5)] * 60)
        sig = Signal(0, "long", float("nan"), 0.0, entry_mode="stop", entry_level=101.0, stop_dist=0.5, entry_until_idx=30)
        setup = Setup("stocks_in_play", "long", (("atr_stop", 0.25), ("target_r", 0.0), ("top_n", 5)))
        rec, why = simulate_trade(day, setup, sig, dataclasses.replace(self.rules, max_cost_to_risk=5.0))
        self.assertEqual(rec["reason"], "stop")
        self.assertLess(rec["pnl_net"], 0)


class StocksInPlayTests(unittest.TestCase):
    def day(self, rvol, rank, first_up=True):
        first = [(100, 101, 99.8, 100.9), (100.9, 101.2, 100.6, 101.0)] if first_up else \
                [(100, 100.2, 99, 99.2), (99.2, 99.4, 98.9, 99.0)]
        d = bars(first + [(100.5, 100.8, 100.2, 100.5)] * 40)
        return dataclasses.replace(d, rvol=rvol, rv_rank=rank, atr=4.0)

    def test_selects_only_unusual_volume_in_first_candle_direction(self):
        k, level, until = sip_trigger(self.day(2.0, 1), "long", 5)
        self.assertEqual((k, level), (1, 101.2))   # decided at 09:25 on the 10-minute range
        self.assertIsNone(sip_trigger(self.day(2.0, 1), "short", 5))
        self.assertIsNone(sip_trigger(self.day(2.0, 1, first_up=False), "long", 5))
        self.assertIsNone(sip_trigger(self.day(2.0, 7), "long", 5))   # not in the top 5
        self.assertIsNone(sip_trigger(self.day(0.8, 1), "long", 5))   # volume not unusual

    def test_relative_volume_and_atr_need_14_days_of_history(self):
        days = business_days(20)
        frame = make_symbol(3, days)
        out = split_days("X", frame)
        self.assertTrue(all(np.isnan(d.rvol) for d in out[:14]))
        self.assertTrue(all(np.isfinite(d.rvol) and np.isfinite(d.atr) for d in out[14:]))
        rank_relative_volume(out)
        self.assertTrue(all(d.rv_rank == 1 for d in out[14:]))


def hourly(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.resample("60min", offset="15min", label="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    return out


class HourlySuiteTests(unittest.TestCase):
    def test_hourly_bars_and_window(self):
        frame = hourly(make_symbol(5, business_days(3)))
        days = split_days("H", frame, bar_min=60)
        self.assertEqual(len(days), 3)
        self.assertEqual(list(days[0].minute), [555, 615, 675, 735, 795, 855, 915])
        self.assertTrue(entry_window_ok(days[1], 0, 10 * 60 + 15, 13 * 60 + 15))   # entry 10:15
        self.assertFalse(entry_window_ok(days[1], 4, 10 * 60 + 15, 13 * 60 + 15))  # entry 14:15 too late

    def test_first_hour_triggers(self):
        day = bars([(100, 102, 99.8, 101.5), (101.5, 102.5, 101.2, 102.4), (102.4, 102.6, 102, 102.2)] + [(102, 102.3, 101.8, 102)] * 4,
                   step=60)
        day = dataclasses.replace(day, prev_close=100.2)
        k, hi, lo = orb_trigger(day, "long", 60, 12 * 60 + 15)
        self.assertEqual((k, hi, lo), (1, 102.0, 99.8))
        k, stop = fh_momentum_trigger(day, "long", 0.01)   # 101.5 / 100.2 - 1 = 1.3%
        self.assertEqual(k, 0)
        self.assertLess(stop, 99.8)
        self.assertIsNone(fh_momentum_trigger(day, "short", 0.01))

    def test_hourly_signals_do_not_change_when_future_bars_appear(self):
        grid = [s for s in build_grid(suite="1h") if s.family != "random_baseline"]
        frame = hourly(make_symbol(9, business_days(10), orb_drift=0.001))
        r = helpers.rules()
        first, last = 10 * 60 + 15, 13 * 60 + 15
        for day in split_days("H", frame, bar_min=60)[1:]:
            full = signals_for_day(day, grid, first, last)
            for k in range(2, day.n):
                part = signals_for_day(dataclasses.replace(day, minute=day.minute[:k], o=day.o[:k], h=day.h[:k],
                                                           l=day.l[:k], c=day.c[:k], v=day.v[:k], vwap=day.vwap[:k]),
                                       grid, first, last)
                for setup, sig in part.items():
                    self.assertEqual(full[setup].sig_idx, sig.sig_idx)


class FilterTests(unittest.TestCase):
    def test_market_stress_and_results_day_skip_entries(self):
        days = business_days(8)
        frame = make_symbol(11, days)
        sym_days = split_days("S", frame)
        index = split_days("^NSEI", make_symbol(12, days, price=25000))
        idx_day = index[-1]
        shocked = dataclasses.replace(idx_day, c=np.full(idx_day.n, idx_day.prev_close * 0.97))
        rules = dataclasses.replace(helpers.rules(capital=50000, broker="dhan"), max_cost_to_risk=5.0)
        grid = [s for s in build_grid() if s.family == "random_baseline"]
        calm = Filters(stress_pct=2.0, index_days={d.day: d for d in index})
        stressed = Filters(stress_pct=2.0, index_days={**{d.day: d for d in index}, idx_day.day: shocked})
        blocked = Filters(blackout={"S": {days[-1]}})
        _, skip_calm, _ = backtest(sym_days[-1:], grid, rules, calm)
        _, skip_stress, _ = backtest(sym_days[-1:], grid, rules, stressed)
        _, skip_event, _ = backtest(sym_days[-1:], grid, rules, blocked)
        self.assertNotIn(("random_baseline_both", "market_stress"), skip_calm)
        self.assertEqual(skip_stress[("random_baseline_both", "market_stress")], 1)
        self.assertEqual(skip_event[("random_baseline_both", "results_day")], 1)


if __name__ == "__main__":
    unittest.main()
