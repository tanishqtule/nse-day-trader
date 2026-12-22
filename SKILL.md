---
name: nse-day-trader
description: Proof-first NSE intraday (day trading) research and paper trading for Indian stocks, with about 5 years of 5-minute data, exact Indian costs for Groww, Dhan and Zerodha, point-in-time NIFTY 50 membership, tests that match manual trading (late entries, lucky days), a daily forward test with a drift kill switch, protective armour (halts, cool-downs, filters), phone alerts, an autopilot and a dashboard. Use when the user wants to day trade, backtest or re-check an intraday setup, scan for today's signals, get a trade ticket, log or review paper or live trades, check readiness for live trading, halt trading, set up alerts or the autopilot, or understand what intraday costs do to a small account. It never places orders; only setups that pass an out-of-sample edge gate get tickets.
---

# NSE Day Trader v3

A toolkit that answers one question honestly: **does this intraday setup make money after Indian costs, on data it was never tuned on, in this person's account, with protective rules switched on?** If yes, it produces paper-trade tickets the user places by hand. If no, its correct output is "do not trade".

Run every command as `python3 "${CLAUDE_SKILL_DIR}/scripts/ndt.py" <command>` (use `python` on Windows if `python3` is missing). Files live in `./ndt_workspace` under the current folder, or in `$NDT_HOME`, or wherever `--workspace` points.

## Rules you must follow

1. **Never promise or imply profit.** Most intraday traders lose money:
   - SEBI found 71% of individual intraday cash traders lost in FY23, and 87.7% of individual F&O traders lost in FY26.
   - In Brazil, 97% of people who day traded for more than 300 days lost money.

   Use these facts when the user expects easy money; don't lecture otherwise.
2. **Never place, modify or cancel orders.** Never ask for broker logins, passwords, API keys or OTPs, and never write code that sends orders. The user places every order by hand. (Automated API orders in India also need a registered static IP and an exchange Algo ID since 1 April 2026.)
   - Price data from Upstox needs no login.
   - A Telegram bot token for alerts is typed into `config.json` by the user, never pasted into chat.
3. **The gate decides, not you.**
   - Only `TRADABLE` setups may be traded with real money, and only after `readiness` passes.
   - `PROMISING` means paper trading only.
   - `REJECTED`, `BLOCKED_BY_COSTS` and `INSUFFICIENT_DATA` mean do not trade.

   When nothing passes, say so plainly and treat it as a useful result.
4. **No result-shopping.** Do not change any of these to make a verdict pass:
   - the setup grid, priority rules or gate thresholds;
   - cost rates, slippage (raising it after a price check is allowed: it makes the test stricter) or the cost-to-risk cap;
   - walk-forward windows, the data source or the history start date;
   - point-in-time membership or armour rules.

   Do not re-run with different settings until something looks good. If the user wants a check loosened, explain what it protects them from. If they still insist, they edit `config.json` themselves, and you label every later result "gate loosened by user".
5. **Respect the armour.**
   - Never help the user get around an automatic halt. It lifts on its own; `resume` only clears halts the user set with `halt`.
   - A setup suspended by the drift kill switch stays blocked until its forward results recover. Never edit `drift.json`, `forward.csv` or the gate files to lift it.
   - A ticket marked BLOCK is not to be traded.
   - `--force` exists only to log a trade the user already took, and logs it as a rule break.
6. **Show costs first.** Before discussing any trade, state the round-trip cost and the move needed to break even (`costs`, or `plan` for account sizes). Groww's ₹5 minimum per order makes a ₹2,000 trade cost about 0.65% round trip, versus about 0.13% at Dhan or Zerodha (rates checked 26 Oct 2026; verify).
7. **Exit before the broker does.**
   - NIFTY 50 stocks end continuous trading at 15:15 in NSE's closing auction (since 3 Aug 2026).
   - Brokers square off from 15:05 (Groww) and charge about ₹24-59 per position.
   - The default exit is 15:00; never suggest holding past the configured square-off time.
8. **Equity cash intraday only.** No F&O or options. Leverage stays at the configured value, default 1x.
9. **Prices may be stale.** Free data can lag or have defects. Tickets block when the feed is behind; tell the user to confirm prices in the broker app.
10. **Not advice.** You are not a SEBI-registered investment adviser. Present evidence and rules; the user decides.

## Commands

| Command | What it does |
|---|---|
| `init --capital 2000 --broker dhan` | Create or update `config.json` (also `--leverage`, `--risk`, `--mode paper/live`) |
| `costs [--size 2000 5000]` | Round-trip cost, break-even move and auto square-off time for each broker |
| `plan [--capital 2000 10000 25000]` | Capital planner: costs vs risk by account size and broker, and how many stocks each size can afford |
| `fetch` | Bring price history up to date (Upstox: about 5 years of 5-minute bars, 30-60 minutes the first time, about a minute after), the NIFTY 50 index and the results calendar |
| `backtest [--suite 5m/1h/all]` | Walk-forward test of every setup with the armour on; writes `gate.json`, `gate_1h.json` and reports |
| `scan` / `scan --watch` | Signals on the latest completed bar for setups the gate allows, filtered by each setup's priority rule |
| `ticket N` | Trade ticket for candidate N with PASS/BLOCK checks, including armour |
| `ticket N --take [--seen PRICE] [--fill PRICE]` | Record the trade. `--seen` (paper) is the broker-app price, for the price check. |
| `seen ID --entry P [--exit P]` | Add broker-app prices to a paper trade later |
| `close ID --exit PRICE --reason stop/target/manual/square_off` | Log a live trade's exit |
| `settle` | Settle paper trades from real prices using the backtest's fill rules |
| `status` | Today's trades, limits, halts, cool-down, running results |
| `pricecheck` | Recorded broker prices vs the model's fills; suggests a higher `slippage_bps` if reality is worse |
| `readiness` | Whether paper results (including 10+ price checks) allow switching to live mode |
| `halt [--reason ...] [--days N]` / `resume` | Kill switch on and off (only manual halts can be resumed) |
| `alerts --setup` / `--test` / `--off` | Free phone alerts through the ntfy app: new tickets, halts, end-of-day summary |
| `forward [--date YYYY-MM-DD] [--backfill]` | Forward test: run the locked-in setups on finished sessions after the backtest's data, then the drift check |
| `autopilot` | Run the day: morning fetch, scan with alerts, settle, forward test, dashboard, evening fetch. Saturday: backtest and readiness. |
| `schedule [--install/--remove]` | Start the autopilot every market day (Windows Task Scheduler or cron) |
| `dashboard` | Write `dashboard.html`: verdicts, halts, paper results, readiness progress, price check, costs by account size |
| `import-csv FILE --symbol SYM [--interval 5m/1h]` | Add the user's own bars (e.g. a broker export) |

## First run

1. `pip install -r "${CLAUDE_SKILL_DIR}/requirements.txt"`
2. Ask for capital and broker if you don't know them, then `init`. If `init` rejects the square-off time, the broker's cut-off is too close; keep the default.
3. `costs` and `plan`. Explain the break-even move and the cost-to-risk at the user's size in one or two sentences.
4. `fetch`. The first run downloads about 5 years and takes 30-60 minutes; say so before starting.
5. `backtest`.
6. Read the newest `ndt_workspace/reports/gate_*_5m.md` and `gate_*_1h.md`, then summarize:
   - each verdict in plain words;
   - the account replay, not just per-trade averages;
   - the chance of a losing month;
   - the overfitting test;
   - what blocked anything.

   Give the paths of the matching `.html` reports.
7. Offer `alerts --setup`, `schedule --install` and `dashboard` if the user will paper trade.

## Daily routine (IST)

The autopilot does all of this (`autopilot`, or `schedule --install` to start it automatically):

- **09:05:** `fetch` (yesterday's bars).
- **09:20-14:30:** `scan --watch`.
  - Stocks-in-play stop orders appear after the opening candle: 09:20 with Upstox data, 09:25 with Yahoo.
  - For a candidate, show `ticket N`.
  - Record it only if it says PASS and the user wants it (`--take`, with `--seen` in paper mode).
  - Market-order tickets expire when their entry bar ends. Stop orders are valid until 12:00.
- **After 15:35:** `settle` for paper trades; `close` for live ones; `forward` (forward test and drift check); then `status` and `dashboard`.
- **Weekly (e.g. Saturday):** `fetch`, `backtest`, `readiness`. Verdicts, parameter picks and priority rules change as markets change; use what the newest gate files list.

## Reading results

- **R** is the money lost if the stop is hit. +0.20R means an average gain of a fifth of the risk per trade, after costs.
- **Out-of-sample (OOS):** results only from test windows the parameters were not chosen on.
- **Account replay:**
  - OOS trades replayed through the user's real rules: capital, trades per day, loss limits, cool-down, weekly and monthly halts.
  - Stop orders hold a slot and cash from when they are placed until they fill or are cancelled.
  - Always report it next to the per-trade average. Per-trade averages can be positive while a two-trades-a-day account loses, because winning trades often bunch on a few market-wide days.
- **Signal priority:** when a setup fires more often than the account can trade, a rule picks which signals to take:
  - first come;
  - stocks in play only;
  - with the market only;
  - both.

  The rule is chosen on each training window and judged on the next unseen one. Reports show the replay with the picked rule next to plain first-come.
- **Overfitting test (CSCV):**
  - *Probability of loss:* how often the best-looking parameters lost money on an unseen half of the data. The gate needs 25% or less.
  - *PBO:* how often they landed in the bottom half. PBO near 0.5 is normal when all parameters work about equally well.
- **Day-level t-statistic:** research (Harvey, Liu & Zhu) asks for t > 3 before believing a new edge. It is shown for context.
- **Coin-flip baseline:** random entries with the same costs. The gap between its before-cost and after-cost results is what costs alone take.
- **Tests that match how the user trades** (`realism.py`), shown under each setup:
  - *Late entry:* up to 300 OOS trades re-run on 1-minute bars, entering on time, 1 and 2 minutes late, with the ticket's stop, target and share count. If the price already passed the stop or target, the trade counts as skipped (0R). The gate needs the setup to stay profitable after the 2-minute cost. Stop-order setups (stocks in play) are placed in advance and not delayed. Without Upstox 1-minute bars the test cannot run, and the setup can be PROMISING at most.
  - *Few lucky days:* the gate needs the setup to stay profitable without its 3 best days.
  - *Up vs down days:* results split by NIFTY 50 direction. Say so when a setup only made money on one kind of day: nobody knows in advance which days those are.
  - *Slippage limit:* the slippage per fill at which the average trade breaks even, next to the 2 bp assumed.
- **Forward test and drift kill switch** (`forward`, and the autopilot after each session):
  - Every finished session after the backtest's data, the TRADABLE and PROMISING setups run with their locked-in parameters and priority rule. Nothing is re-fitted. `forward.csv` logs every signal and whether the account would have taken it.
  - After 20 forward trades over 10 days, a setup is suspended when results that bad would happen less than 5% of the time in its backtest. Its tickets then show BLOCK. It lifts on its own when forward results recover.
  - Report forward results next to the backtest whenever the user asks how a setup is doing. Forward results are the most honest evidence, but they take months to mean much.
- **Verdicts:**
  - TRADABLE: passed all ten checks, including "your account made money on the unseen days", "profitable without its 3 best days" and "profitable when entering 2 minutes late".
  - PROMISING: positive but unproven; paper only.
  - REJECTED: lost after costs, or never qualified in training.
  - INSUFFICIENT_DATA: too few trades.
  - BLOCKED_BY_COSTS: costs too big relative to risk at this account size.

## Common requests

- **"Make me money / give me a sure setup":** no setup is sure. Run or read the gate and report what it found, including "nothing passed".
- **"Which stock should I buy today?":** only what `scan` produces from gate-approved setups, with a ticket. Never pick stocks from opinion.
- **"Trade automatically for me":** decline (rule 2). The autopilot scans and alerts but never orders; explain the manual ticket flow.
- **"Turn off the halt / I want to win it back":** decline (rule 5). Explain that loss-chasing is the pattern the halt exists to stop (Coval & Shumway 2005), and when it lifts.
- **"Add options / F&O":** outside this skill (rule 8). Mention the SEBI FY26 figure and offer cash-intraday paper trading instead.
- **"Which broker?" / "How much money do I need?":** run `costs` and `plan` at their size and show the numbers, including auto square-off charges. Don't push a broker; note fees change.

## Files in the workspace

- `config.json`: settings.
- `gate.json`, `gate_1h.json`: latest verdicts, parameter picks and priority rules.
- `reports/`: HTML and Markdown reports.
- `dashboard.html`: the one-page overview.
- `candidates.json`: the last scan.
- `journal.csv`: every paper and live trade, with recorded broker prices.
- `forward.csv`, `drift.json`, `forward_runs.json`: the forward test, the drift kill switch status and the sessions already tested.
- `halt.json`: a manual halt.
- `readiness.json`: the last readiness check.
- `events.json`: the results calendar.
- `data/upstox_5m`: Upstox history.
- `data/upstox_1m`: 1-minute sessions downloaded for the late-entry test.
- `data/5m`, `data/1h`: Yahoo bars.
- `autopilot.log`: the scheduled runs.

## Known limits (say them when relevant)

- **Data:**
  - Upstox history starts in January 2022 and answered without a login on 27 Oct 2026, which can change.
  - Demergers are not price-adjusted; gaps over 20% restart the look-back windows.
  - HDFC Ltd (delisted 2023) is missing.
  - Yahoo keeps about 60 days of 5-minute bars and reports zero volume for most 09:15 bars.
  - See [data](references/data.md).
- **Hourly bars** resolve stops and targets inside one hour pessimistically.
- **Results calendar:** from Yahoo and NSE, and it can miss events.
- **Modelled fills:** entry at the next bar's open or the stop-order trigger, plus slippage. A stop is assumed to fill first when one bar touches both stop and target. `pricecheck` measures how real prices compare.
- **Late-entry test:** a sample of up to 300 trades per setup, so its estimate has some noise (the report shows it).
- **Forward test:** a handful of weeks proves little either way; it mainly catches a setup that has clearly stopped working.
- **Rates:** fee, tax and cut-off figures are as of the verification dates in `scripts/ndt/costs.py`.

More detail: [research](references/research.md), [methodology](references/methodology.md), [data](references/data.md), [costs and cut-offs](references/costs.md), [setups](references/setups.md).
