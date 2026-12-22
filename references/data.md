# Data sources and their defects

Checked on 27 October 2026. Both sources are free and unofficial. Confirm prices in your broker app before acting.

## Upstox (default, `"data_source": "upstox"`)

**What it gives:**
- 5-minute bars back to 3 January 2022 (about 1,200 sessions).
- Today's bars from a separate endpoint during the session.

**Login:** on 27 Oct 2026 both endpoints answered without a login or API key. That can change. If Upstox starts refusing, `fetch` and `scan` fall back to Yahoo and say so. To switch permanently, set `"data_source": "yahoo"`.

**Endpoints:**
- `GET https://api.upstox.com/v3/historical-candle/{instrument_key}/minutes/5/{to}/{from}`. One calendar month at most per request; a two-month range is refused.
- `GET https://api.upstox.com/v3/historical-candle/intraday/{instrument_key}/minutes/5` for today's bars.
- Instrument keys come from `https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz`, cached for a week.

**Rate:**
- Requests are spaced to at most 4 a second, 400 a minute and 1,800 per 30 minutes, with back-off if the server asks.
- The first full download (61 stocks plus the index, 58 months each) takes 30-60 minutes. Later `fetch` runs only get the current month.

**Storage:** `data/upstox_5m/<SYMBOL>.csv.gz`, plus `_months.json` listing the finished months.

**1-minute bars for the late-entry test:**
- `backtest` downloads one session at a time for the sampled trades of setups that are positive after costs: at most 300 per setup.
- They are stored in `data/upstox_1m/<SYMBOL>/<date>.csv.gz`. Sessions with no data are remembered as `<date>.none`, so they are not asked for again.
- Checked on 28 Oct 2026 with 40 sessions from 10 stocks: each download took about a quarter of a second, and the on-time 1-minute entry price matched the 5-minute model's entry exactly.
- Yahoo keeps 1-minute bars for only a few weeks, so with `"data_source": "yahoo"` the late-entry test cannot run. The best verdict is then PROMISING.

**Today's session for the forward test:** after the close, the intraday endpoint serves the whole day (75 five-minute bars). The history endpoint only has it from the next day. On 28 Oct 2026, `forward` read the full session for every NIFTY 50 stock this way.

**Quality checks (27 Oct 2026):**
- **09:15 volume:** included. On 21 Oct 2026, RELIANCE's 09:15 bar carried 1.68 million shares, where Yahoo showed 0.
- **Prices vs Yahoo:** over 14-23 Oct 2026, 5-minute closes for RELIANCE, HDFCBANK, INFY, SBIN and TCS matched Yahoo within 1 bp in 70-74% of bars. The median difference was 0-0.8 bp.
- **Volume vs Yahoo:** Yahoo's daily volume was 5-9% lower.
- **Splits and bonuses:** adjusted. Bajaj Finance's June 2025 split and bonus show no jump.
- **Demergers:** not adjusted. TMPV (Tata Motors) shows Rs 660.75 on 13 Oct 2025 and Rs 400 on 14 Oct 2025. The toolkit treats any overnight gap beyond 20% as a corporate action:
  - yesterday's levels count as unknown that day;
  - the 14-day volume and range windows start again.
- **Delisted companies:** not served. HDFC Ltd is missing, so the NIFTY 50 has 49 tradable members in tests before 13 Jul 2023.
- **Renamed symbols:** handled. LTIMindtree trades as LTM, Tata Motors as TMPV, Zomato as ETERNAL.
- **Closing auction:** after 15:15 the F&O stocks are in the closing auction (from 3 Aug 2026). The 15:15 and 15:20 bars show no volume and the 15:25 bar carries the auction. The toolkit exits at 15:00.

## Yahoo Finance (`"data_source": "yahoo"`, and the fallback)

**What it gives:**
- About 60 days of 5-minute bars. Every `fetch` adds to the saved file, so the history grows if you keep fetching.
- About 2 years of hourly bars.

**Defects:**
- **09:15 volume:** the bar reports zero volume on most days: 82% of stock-days in the 30 Jul-26 Oct 2026 cache. The volume is missing, not moved: Yahoo's 09:20 volume matches Upstox's 09:20 volume. With Yahoo data, relative volume and the stocks-in-play opening candle therefore use the first 10 minutes instead of the paper's 5.
- **09:15 open:** it can differ from the exchange's opening price. On 22 Oct 2026, RELIANCE showed 1203.40 on Yahoo and 1206.20 on Upstox.

## NIFTY 50 membership (survivorship bias)

**Why it matters:** testing today's list on past years is biased. Stocks join after they have risen, and the ones that fell out are missing. So backtests on the built-in NIFTY 50 universe trade a stock only on days it was in the index.

**Changes since January 2022** (`scripts/ndt/membership.py`):

| Effective | In | Out |
|---|---|---|
| 31 Mar 2022 | Apollo Hospitals | Indian Oil |
| 30 Sep 2022 | Adani Enterprises | Shree Cement |
| 13 Jul 2023 | LTIMindtree | HDFC Ltd (merger) |
| 28 Mar 2024 | Shriram Finance | UPL |
| 30 Sep 2024 | Bharat Electronics, Trent | Divi's Laboratories, LTIMindtree |
| 28 Mar 2025 | Jio Financial, Eternal | BPCL, Britannia |
| 30 Sep 2025 | IndiGo, Max Healthcare | Hero MotoCorp, IndusInd Bank |
| 30 Sep 2026 | BSE | Wipro |

**What is left out:**
- The February 2026 review made no NIFTY 50 change.
- Temporary demerger placeholders are ignored: Jio Financial in July-August 2023, and the Tata Motors commercial-vehicle business in late 2025.

**After a future change:** if NSE's live list differs from the built-in one, `backtest` says so. Days after 26 Oct 2026 then use the live list, and the change table needs a new row.

## Sources

- Upstox API community announcement (minute and hour data from January 2022): https://community.upstox.com/t/get-historical-data-in-any-time-frame-you-wished-we-built-new-releases-at-upstox-api/8845
- NIFTY 50 constituent history: https://en.wikipedia.org/wiki/NIFTY_50
- BSE replaces Wipro, effective 30 Sep 2026: https://www.bajajbroking.in/share-market-news/nifty-rejig-bse-replaces-wipro-in-nifty-50 (NSE Indices press release of 10 Aug 2026: https://niftyindices.com/Press_Release/ind_prs10082026.pdf)
- No NIFTY 50 change in the February 2026 review: https://www.bajajbroking.in/share-market-news/nifty-indices-rejig-february-2026-which-stocks-were-added-and-dropped-from-nifty-100-500-next-50-and-more
