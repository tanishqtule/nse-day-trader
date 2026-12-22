# Research behind the toolkit

What published work says, what it means for a small Indian account, and what this toolkit found when it tested the ideas on real NSE data (v3, checked 27 October 2026).

## 1. Who wins at day trading

- **SEBI, intraday cash segment (FY2022-23):**
  - 71% of individual intraday traders lost money; 76% of those under 30 lost.
  - Loss-makers paid trading costs equal to another 57% of their losses.
  - Traders with more than 500 trades a year lost more often (80%).
- **SEBI, equity F&O (FY2025-26):** 87.7% of individual traders lost money. Aggregate net losses were ₹91,685 crore.
- **Chague, De-Losso & Giovannetti, "Day Trading for a Living?" (Brazil, SSRN 3423101):**
  - Sample: 1,551 people who day traded mini-index futures for more than 300 days.
  - 97% lost money.
  - Only 1.1% earned more than the minimum wage.
  - The authors found no evidence that traders improved with experience.

**Design consequence:** the default answer is "do not trade". A setup must prove itself before it gets a ticket.

## 2. Setups with published evidence

### Opening range breakout on "stocks in play"

- **Zarattini, Barbon & Aziz (2024), "A Profitable Day Trading Strategy for the U.S. Equity Market",** US stocks, 2016-2023.
- **The rules:**
  - Trade only the 20 stocks with the highest relative volume in the first 5 minutes (at least 100% of their 14-day average).
  - Trade in the direction of the first candle, entering with a stop order at its high or low.
  - Place the stop at 10% of the 14-day ATR.
  - Exit at the close.
- **Reported results:** 1,637% total net return and a Sharpe ratio of 2.81. Without the relative-volume filter, the same breakout returned 29% (Sharpe 0.48).
- **Edge by relative volume:** average net profit per trade rose from −0.02R below 100% relative volume to +0.38R above 30×.
- **Opening-range length:** 5-minute ranges did far better than 15-, 30- or 60-minute ranges.
- **Costs:** commissions of $0.0035 per share. Indian costs at small size are far higher; see section 6.
- **Here:** with Upstox data (v3), the opening candle and relative volume use the paper's first 5 minutes. With Yahoo data, which lacks most 09:15 volume, they use 10.

### Intraday momentum

- **Gao, Han, Li & Zhou (2018), "Market Intraday Momentum", *Journal of Financial Economics*:**
  - On SPY, 1993-2013, the first half-hour return (from the previous close) predicted the last half-hour return.
  - In-sample R² was about 1.6%.
  - A timing strategy reached a Sharpe ratio of about 1.08 before costs.
  - The effect was stronger on volatile, high-volume and news days.
- **Motwani, Burrin & Sharma (2024, preprint, not peer reviewed):**
  - Found intraday momentum toward the last 20 minutes (15:10-15:30) in NSE futures, 2021-2024.
  - The effect was small: out-of-sample R² about 3%.
  - All results are before costs, which they estimate at about 16 basis points.
- **For a retail MIS account,** the last 20 minutes are unusable. NIFTY 50 stocks end continuous trading at 15:15 in NSE's closing auction (from 3 August 2026), and brokers square off from 15:05-15:12.

## 3. Testing without fooling yourself

- **Bailey, Borwein, López de Prado & Zhu, "The Probability of Backtest Overfitting" (*Journal of Computational Finance*):**
  - Combinatorially symmetric cross-validation (CSCV) estimates how often the best-looking parameter choice falls in the bottom half on unseen data.
  - This toolkit reports PBO, and gates on the same splits' probability of loss. PBO is close to 0.5 whenever all parameter choices work equally well, so on its own it is not a reason to reject a setup.
- **Harvey, Liu & Zhu (2016), *Review of Financial Studies*:** because so many ideas are tested, a new finding should clear a t-statistic of 3.0, not 2.0. Reports show a day-level t-statistic for comparison.
- **Day-block bootstrap and Bonferroni correction:** trades on the same day move together, and several setups are tested at once. Both make honest confidence intervals wider.
- **Survivorship bias:**
  - Testing today's index members on past years overstates results: stocks enter the NIFTY 50 after they have risen, and the ones that fell out are missing.
  - v3 rebuilds the NIFTY 50 for every day since January 2022 (eight changes; see [data.md](data.md)) and trades only that day's members.
- **Choosing which signals to take is also a choice that can overfit.** v3 picks the signal-priority rule on training windows only and reports the out-of-sample result next to plain first-come.

## 4. Behaviour

- **Coval & Shumway (2005), "Do Behavioral Biases Affect Prices?", *Journal of Finance*:**
  - CBOT traders with morning losses were more likely to take above-average risk in the afternoon (31.2% vs 27%).
  - They traded larger.
  - Their price-setting trades reversed faster.
- **Design consequence:** the armour includes:
  - a cool-down after each losing trade;
  - daily, weekly and monthly loss limits;
  - a losing-streak halt and a rule-break halt;
  - automatic halts that cannot be resumed early.

## 5. India-specific market facts that changed the design

- **Closing auction (from 3 August 2026):** NSE F&O stocks, including all NIFTY 50 stocks, stop continuous trading at 15:15. Their close is set by an auction from 15:20 to 15:35.
- **Broker square-off times and charges:**
  - Dhan squares off cash intraday at 15:10.
  - Zerodha squares off closing-auction stocks at 15:12 and charges ₹50 + GST per order.
  - Groww charges ₹50 + GST per position left open; a 13 October 2026 broker survey reports a 15:05 cut-off for its F&O stocks.
  - The default exit is therefore 15:00, and the config refuses a square-off time within 5 minutes of the broker's cut-off.
- **Tick sizes (from 15 April 2025):** ₹0.01 below ₹250, ₹0.05 up to ₹1,000, ₹0.10 up to ₹5,000. Tickets round stops away from the entry.
- **Free data:** see [data.md](data.md). Two corrections to v2:
  - Yahoo's missing 09:15 volume is dropped, not moved into the 09:20 bar.
  - Upstox serves the 09:15 volume and about 5 years of 5-minute history without a login (on 27 Oct 2026).
- **Price levels:** with ₹2,000 and no leverage, 15 of the 50 NIFTY 50 stocks cost more than the whole account per share (prices of 26 October 2026), so they cannot be traded at all.

## 6. What this toolkit found (₹2,000 account, 1% risk, no leverage)

Tested on 28 Oct 2026: 60 stocks (NIFTY 50 members as of each day), 1,188 trading days from 3 Jan 2022 to 27 Oct 2026, Upstox 5-minute bars. Exits at 15:00, results-day and market-stress filters on.

| Test | Groww fees | Dhan fees (Zerodha costs the same per trade) |
|---|---|---|
| 5-minute suite, 8 setups | every setup blocked by costs. A typical signal's costs were 1.0x to 4.2x the money at risk. | every setup REJECTED: -0.07R to -0.30R per trade after costs on unseen data |
| Hourly suite, 4 setups | every setup blocked (costs 0.8x the money at risk) | every setup REJECTED. Three never made money in any training window; first-hour momentum short lost 0.18R per trade. |
| Coin-flip baseline | n/a | -0.06R before costs, -0.22R after (5-minute); -0.03R before, -0.11R after (hourly) |

**The opening-range short, which v2 called PROMISING on 59 days:**
- Over 4.8 years it lost 0.07R per trade on 3,345 unseen trades (95% range -0.15 to +0.02).
- The two-trades-a-day account lost ₹394, with a 62% chance of a losing month.
- It made +0.21R per trade on days the NIFTY 50 fell and lost 0.38R on days it rose.
- Of 505 stretches of 59 trading days, 17% showed a profit. The stretch v2 happened to test (30 Jul to 23 Oct 2026, +0.64R per trade in this run) was the best of them; only a window overlapping the same weeks matched it.
- The short sample was not wrong about those days; those days were not typical.

**Stocks in play, short:** the account replay made ₹115 over 4.8 years. But the average trade lost 0.07R, and without its 3 best days the account lost ₹242. That is a lottery ticket, not an edge.

**Read this as:**
- Nothing tested here makes money at ₹2,000 after costs, on 4.8 years of unseen data.
- Wherever a setup showed a profit, it came only on days the NIFTY 50 moved its way: shorts on falling days, longs on rising days. That is the market's direction, which nobody knows in advance, not an edge in the setup.
- The broker's minimum fee alone rules out Groww at this size.
- With no PROMISING setup, the scanner issues no tickets. The weekly re-test keeps checking.

## Sources

- SEBI intraday study press release (24 July 2024): https://www.sebi.gov.in/media-and-notifications/press-releases/jul-2024/sebi-study-finds-that-7-out-of-10-individual-intraday-traders-in-equity-cash-segment-make-losses_84948.html
- SEBI FY26 F&O study (20 August 2026), summarised at https://www.policyedge.in/p/nearly-9-in-10-individual-fo-traders-lost-money-as-participation-fell-18-sebi-studies
- Zarattini, Barbon & Aziz (2024): https://www.alexandria.unisg.ch/entities/publication/ab50f49b-4d5c-4aa8-aaa1-af7a4c131008
- Zarattini & Aziz (2023): https://papers.ssrn.com/abstract=4416622
- Gao, Han, Li & Zhou (2018): https://www.sciencedirect.com/science/article/abs/pii/S0304405X18301351
- Motwani, Burrin & Sharma (2024): https://www.researchgate.net/publication/383567351_Hedging_Demand_and_Intraday_Momentum_within_the_Indian_Stock_Market
- Bailey, Borwein, López de Prado & Zhu: https://papers.ssrn.com/abstract=2326253
- Harvey, Liu & Zhu (2016): https://www.nber.org/papers/w20592
- Chague, De-Losso & Giovannetti: https://quantpedia.com/retail-day-trading-is-an-uphill-battle/
- Coval & Shumway (2005): https://ideas.repec.org/a/bla/jfinan/v60y2005i1p1-34.html
- NSE closing auction session: https://www.outlookbusiness.com/markets/stock-market-timings-change-from-today-how-sebis-closing-auction-will-work
- Broker square-off times: https://dhan.co/support/general/market-session-status-and-timing/what-are-the-dhan-intraday-auto-square-off-timings/ , https://support.zerodha.com/category/trading-and-markets/trading-faqs/market-sessions/articles/intraday-auto-square-off-timings , https://groww.in/help/stocks,-f&o,-ipo-&-mtf/sx-pricing/what-are-intraday-charges , https://onetradejournal.com/brokers/auto-square-off-times-and-charges
- NSE tick sizes: https://www.angelone.in/news/market-updates/nse-revises-tick-size-for-stocks-and-indices-from-april-15-what-traders-need-to-know
- Upstox candle data (minute and hour history from January 2022): https://community.upstox.com/t/get-historical-data-in-any-time-frame-you-wished-we-built-new-releases-at-upstox-api/8845
- Indian historical-data API comparison (14 Oct 2026): https://onetradejournal.com/trading-apis/historical-data-api-india
- NIFTY 50 constituent changes: https://en.wikipedia.org/wiki/NIFTY_50 , https://www.bajajbroking.in/share-market-news/nifty-rejig-bse-replaces-wipro-in-nifty-50
