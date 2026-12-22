# Setups and parameter grid

Each setup takes at most one trade per stock per day.

- **5-minute suite:** entries between `first_entry_time` (09:30) and `last_entry_time` (14:30); everything squares off at 15:00. Stocks-in-play is the exception: its stop orders go in after the opening candle (09:20 with Upstox data, 09:25 with Yahoo) and may fill until 12:00.
- **Hourly suite:** entries from 10:15 to 13:15; exit at the 14:15 open. With Upstox data, hourly bars are built from the 5-minute bars.
- **Which signals the account takes:** a priority rule, picked walk-forward (see methodology).

Stops sit 0.05% beyond the signal bar's extreme unless stated otherwise.

## 5-minute suite

### Opening-range breakout (`orb`), long and short
- **Range:** the high and low of the first 15 or 30 minutes.
- **Signal:** the first 5-minute close above the range high (long) or below the range low (short). The signal bar must start by 12:00.
- **Stop:** the range middle (`mid`) or the far side of the range (`far`).
- **Target:** 1.0R, 1.5R, 2.0R, or none.
- **Grid:** 16 combinations per side.

### VWAP pullback (`vwap_pullback`), long and short
- **Trend:** the last 6 or 12 bars all closed above session VWAP (long) or below it (short).
- **Signal:** a bar touches VWAP and closes back on the trend side, between 10:00 and 14:00.
- **Stop:** beyond that bar or VWAP, whichever is further.
- **Target:** 1.0R, 1.5R or 2.0R.
- **Grid:** 6 combinations per side.

### Previous-day breakout (`prevday_breakout`), long and short
- **Signal:** a fresh close above yesterday's high (long) or below yesterday's low (short), between 09:30 and 13:00.
- **Stop:** beyond the breakout bar.
- **Target:** 1.0R, 1.5R, 2.0R, or none.
- **Grid:** 4 combinations per side.

### Stocks in play (`stocks_in_play`), long and short
After Zarattini, Barbon & Aziz (2024).

- **Selection:** each day, rank that day's index members by relative volume: opening-window volume divided by its 14-day average. Only the top 5 or top 10, with relative volume of at least 1.0, qualify.
- **Direction:** the opening candle decides it. Up means long only; down means short only.
- **Entry:** a stop order at the candle's high (long) or low (short), placed when the candle closes and cancelled if unfilled by 12:00.
- **Stop:** 10%, 25% or 50% of the 14-day ATR from the actual fill.
- **Target:** none (hold to square-off) or 2R.
- **Grid:** 12 combinations per side.
- **Opening window:**
  - With Upstox data (the default), the opening candle is the first 5 minutes, as in the paper.
  - With Yahoo data it is 10 minutes, because Yahoo reports zero volume for most 09:15 bars.
- **Differences from the paper that remain:**
  - top 5 or 10 of 50 stocks, instead of 20 of thousands;
  - exit at 15:00, not the close;
  - Indian costs.

## Hourly suite

### First-hour breakout (`orb60`), long and short
- **Signal:** the first hourly close beyond the first hour's range. The signal bar must start by 12:15.
- **Stop:** the range middle or far side.
- **Target:** 1R, 2R, or none.
- **Grid:** 6 combinations per side.

### First-hour momentum (`fh_momentum`), long and short
- **Signal:** the move from yesterday's close to the end of the first hour (10:15) is at least +0.5% / +1.0% (long) or at most −0.5% / −1.0% (short).
- **Entry and stop:** enter at 10:15, with the stop beyond the first hour's low (long) or high (short).
- **Target:** 1.5R or none.
- **Grid:** 4 combinations per side.
- **Research link:** related to Gao et al. (2018). Their stronger effect is in the last half hour, which a retail MIS account cannot trade.

## Coin-flip baseline (`random_baseline`)
- **5-minute suite:** one random time per stock per day, between 10:00 and 14:00 (bar starts), with a 0.5% stop.
- **Hourly suite:** a random bar starting between 10:15 and 12:15, with a 1.0% stop.
- **Both:** random side and a 1R target. It is never traded.

## Adding a setup
1. Write a trigger in `scripts/ndt/setups.py` and add its grid in `build_grid`.
2. List the family in `SUITES`.
3. Extend the tests.

Each new family raises the multiple-testing divisor: more ideas tested means more proof required.
