# Methodology

## Why "proof first"

A backtest that picks the best of many settings on the same data it reports on will almost always look profitable: that is fitting noise. This toolkit:

- separates choosing parameters from judging them;
- charges every rupee of Indian cost;
- applies the same armour rules as live trading;
- trades only stocks that were in the index on each day;
- replays results through your real account rules before calling anything tradable.

## Two suites

| Suite | Bars | History | Setups |
|---|---|---|---|
| 5m | 5-minute | Upstox: from January 2022 (about 1,200 sessions). Yahoo: about 60 days, growing with every `fetch` | opening-range breakout, VWAP pullback, previous-day breakout, stocks in play |
| 1h | hourly | Upstox: built from the 5-minute bars, from January 2022. Yahoo: about 2 years of hourly bars | first-hour breakout, first-hour momentum |

Each suite has its own walk-forward settings, its own gate file (`gate.json`, `gate_1h.json`) and its own reports.

## Pipeline

1. **Data** (details in [data.md](data.md)):
   - Regular-session bars only (09:15-15:30 IST).
   - 5-minute days with fewer than 40 of 75 bars, and hourly days with fewer than 6 of 7, are dropped.
   - "Previous day" values count as unknown if the last full session is more than 5 calendar days back.
   - An overnight gap beyond 20% is treated as a corporate action (demergers are not price-adjusted). Previous-day values count as unknown that day, and the 14-day windows restart.
   - **Relative volume** is the opening window's volume divided by its 14-day average. The window is 5 minutes with Upstox data, as in Zarattini et al. Yahoo usually shows zero volume for the 09:15 bar, so it is 10 minutes with Yahoo data.
   - **ATR** is the 14-day average daily true range.
2. **Universe.** On the built-in NIFTY 50, a stock is traded only on days it was in the index (point-in-time membership, January 2022 onward). Relative-volume ranks are computed among that day's members.
3. **Signals.** Each setup decides using only bars up to its decision point, plus earlier days. Tests check that adding future bars never changes a past signal, for both suites.
4. **Fills:**
   - Close-based setups enter at the next bar's open, plus adverse slippage (default 2 basis points).
   - Stop-order setups (stocks in play) fill at the trigger, or at a worse open if price gaps past it. A stop inside the fill bar counts as stopped out.
   - When a bar touches both stop and target, the stop is assumed first.
   - A gap through the stop fills at the worse open.
   - Targets never fill better than the target.
   - Anything open is squared off at the open of the square-off bar: 15:00 for 5-minute bars, 14:15 for hourly bars.
5. **Armour in the backtest:**
   - No entries on a stock's results day or the next trading day.
   - No entries while NIFTY 50 is 2% or more from yesterday's close.
   - Signals whose cost estimate exceeds 25% of the money at risk are skipped.
6. **Sizing.** Whole shares only. Quantity is the smaller of:
   - what your cash allows (capital × leverage);
   - what your risk budget allows (capital × risk % ÷ stop distance).
7. **Walk-forward.**
   - Training and test windows: 30 training days then 5 test days (5m), or 120 then 20 (hourly).
   - In each training window, every parameter combination of a setup and side is ranked by the t-statistic of net R per trade. A combination needs at least 30 trades (40 hourly) to be ranked.
   - If even the best combination lost money, the setup sits out the next window.
   - The chosen combination is applied to the unseen test window.
8. **Signal priority, also walk-forward.**
   - On each training window, the chosen combination's training trades are replayed through your account under four rules:
     - first come;
     - stocks in play (top 10 opening relative volume);
     - with the market (longs only while NIFTY 50 is above its open, shorts only below);
     - both.
   - The rule with the highest training P&L is used on the next unseen window. Ties keep "first come".
   - Every rule uses only information known when the signal fires.
   - Reports show the out-of-sample account result with the picked rule and with plain first-come, so a rule that only looked good in hindsight shows up as a loss.
9. **Overfitting test (CSCV).**
   - All days are split into up to 16 blocks.
   - For every way of choosing half the blocks as "training", the best combination in training is checked on the other half.
   - Two numbers come out: the probability of backtest overfitting (how often the winner lands in the bottom half) and the probability of loss (how often the winner loses money).
10. **Tests that match how you trade** (`realism.py`):
    - **Late entry.** Up to 300 out-of-sample market-entry trades, spread evenly over the whole period, are re-run on 1-minute bars: on time, 1 minute late and 2 minutes late.
      - The ticket's stop, target and share count are kept.
      - R is measured against the ticket's risk.
      - If the price has already passed the stop or the target when you would get in, the trade is skipped (0R).
      - The average change per trade from the delay is added to the setup's out-of-sample average. That adjusted figure must stay above 0 at 2 minutes.
      - On-time entries on 1-minute bars match the model's entry price exactly; exits can differ slightly, because 1-minute bars resolve stop-or-target bars better.
      - Stocks-in-play entries are stop orders placed in advance, so they are not delayed.
    - **Few lucky days.** Without its 3 best days, the out-of-sample record must still average above 0R.
    - **Up and down days.** The same trades split by whether NIFTY 50 closed above or below the previous close. Reported, not gated.
    - **Slippage limit.** P&L falls linearly as slippage rises (entries and stop or square-off exits pay it; target exits are limit orders and don't). The break-even slippage per fill is therefore exact. Reported, not gated.
11. **The gate.** It looks at the out-of-sample record and runs ten checks:
    - at least 100 trades;
    - mean net R above 0;
    - the day-block bootstrap lower bound above 0, at 5% divided by the number of setups tested;
    - profit factor of at least 1.10;
    - profitable in at least 60% of the test windows it traded;
    - still positive with costs × 1.5 and slippage × 2;
    - CSCV probability of loss of 25% or less;
    - the account replay (with the picked priority rule) made money on the unseen days;
    - still above 0R without the 3 best days;
    - still above 0R after the 2-minute late-entry cost. If the 1-minute bars can't be had, this check counts as not passed, so the best verdict is PROMISING.

    Verdicts:
    - All ten give TRADABLE.
    - Positive but missing some gives PROMISING.
    - A loss gives REJECTED.
    - Too few trades gives INSUFFICIENT_DATA.
    - Every signal priced out gives BLOCKED_BY_COSTS.

    The report also shows a day-level t-statistic against the t > 3 hurdle.
12. **Account replay.** Out-of-sample trades are replayed through your rules:
    - capital;
    - trades per day;
    - daily loss limit and losing-streak stop;
    - a 30-minute cool-down after each loss;
    - weekly (5%) and monthly (10%) loss limits;
    - one position per stock.

    How signals are taken:
    - Market-entry signals take a slot at their entry bar.
    - Stop orders take a slot and cash when they are placed (right after the opening candle) and hold them until they fill or are cancelled at 12:00, as at a broker.
    - Signals at the same moment are ranked by opening relative volume.

    Daily results, including zero days, are resampled into 10,000 simulated 21-day months.

## Why resample days, not trades

Trades on the same day share one market. On a sharp sell-off day, dozens of short signals win together. Treating them as independent overstates the evidence. Resampling whole days keeps them together.

## Forward test and drift kill switch

The backtest's last day is the line between past and future. Every finished session after it is a forward day:

1. **Run.** The setups that may get tickets (TRADABLE, PROMISING) run on that day's bars with the parameters and priority rule locked in the gate files. The same engine, armour filters and fills as the backtest are used. Nothing is re-fitted.
2. **Log.** Every signal goes to `forward.csv` with its result. A combined account replay marks the ones your account would have taken.
3. **Check.**
   - The backtest's out-of-sample days are resampled, as many days at a time as the forward record has, 4,000 times.
   - The p-value is the share of draws whose average per trade is at or below the forward average.
   - After at least 20 forward trades over 10 days:
     - below 5%: suspended (tickets BLOCK, phone alert);
     - below 20%: warning;
     - otherwise: ok.
4. **Recovery.** Suspended setups keep being forward-tested. The suspension lifts on its own once the p-value climbs back above 5%.

Forward results are compared at the level of the setup and side, not one parameter set, because the gate judges the procedure of re-picking parameters each week.

## Live armour

The same rules run live:

- **Kill switch:** `halt` and `resume`.
- **Automatic halts:** a weekly or monthly loss limit, three losing days in a row, or more than one rule break in seven days. These lift on their own and cannot be resumed early.
- **Per-ticket checks:** cool-down, market stress, results day, feed freshness, the setup's priority rule and the drift kill switch.
- **Price rounding:** NSE tick sizes, with stops rounded away from the entry.
- **Price check:** before live trading, `readiness` needs at least 10 recorded broker-app prices whose median slippage is within the model's assumption. If real prices are worse, raise `slippage_bps` and re-run the backtest.

## What this does not protect against

- **Regime change.** A setup that worked recently can stop working. Weekly re-runs and the drift kill switch catch this, but only after some losses.
- **Execution you can't model.** Hesitation, app outages, freak spikes inside a bar.
- **Data errors in a free feed.** Missing results dates, wrong bars, unadjusted corporate actions. Check prices against your broker.
