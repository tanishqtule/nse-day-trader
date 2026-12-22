# Costs, cut-offs and tick sizes (NSE equity intraday, MIS)

Checked on 26 October 2026. Rates change. Compare with your first contract note and update `custom_fees` in `config.json` (set `"broker": "custom"`) if anything differs.

## Broker brokerage, per executed order

| Broker | Intraday brokerage | Minimum | Annual maintenance | Source |
|---|---|---|---|---|
| Groww | lower of ₹20 or 0.1% | ₹5 per order, or 2.5% of order value if lower | ₹0 | https://groww.in/pricing |
| Dhan | lower of ₹20 or 0.03% | none | ₹0 (individuals) | https://dhan.co/pricing |
| Zerodha | lower of ₹20 or 0.03% | none | about ₹354 a year incl. GST | https://zerodha.com/charges |

## Auto square-off for NIFTY 50 stocks (all are in NSE's closing auction)

| Broker | Cut-off | Charge if the broker squares you off | Source |
|---|---|---|---|
| Groww | 15:05 (reported for F&O stocks; its help page says positions open after 15:20 are charged) | ₹50 + GST per position | groww.in help; onetradejournal.com survey, 13 Oct 2026 |
| Dhan | 15:10 | ₹20 + GST per order | dhan.co support |
| Zerodha | 15:12 | ₹50 + GST per order | support.zerodha.com |

The default exit is 15:00. `init` refuses a square-off time within 5 minutes of your broker's cut-off. On a ₹2,000 account, one ₹59 auto square-off charge is about 3% of your capital.

## Statutory and exchange charges (same at every broker)

| Charge | Rate | Applies to |
|---|---|---|
| STT | 0.025% | sell side; rounded to the nearest rupee |
| NSE transaction charge | about 0.00307% (Groww lists 0.00297%) | both sides |
| SEBI turnover fee | ₹10 per crore (0.0001%) | both sides |
| IPFT | about ₹10 per crore | both sides |
| GST | 18% | on brokerage + exchange + SEBI + IPFT |
| Stamp duty | 0.003% | buy side |

## Round trip for one trade (buy and sell at the same price)

| Trade value | Groww | Dhan / Zerodha |
|---|---|---|
| ₹1,000 | ₹11.91 (1.19%) | ₹0.82 (0.08%) |
| ₹2,000 | ₹13.01 (0.65%) | ₹2.63 (0.13%) |
| ₹5,000 | ₹13.34 (0.27%) | ₹5.08 (0.10%) |
| ₹10,000 | ₹27.67 (0.28%) | ₹11.15 (0.11%) |

If you risk 1% of ₹2,000 (₹20) per trade, a ₹13 round trip is 65% of your risk before the trade moves. The default cost cap (25% of risk) blocks such trades.

## NSE tick sizes (cash market, from 15 April 2025)

| Price | Tick |
|---|---|
| up to ₹250 | ₹0.01 |
| ₹250-1,000 | ₹0.05 |
| ₹1,000-5,000 | ₹0.10 |
| ₹5,000-10,000 | ₹0.50 |
| ₹10,000-20,000 | ₹1.00 |
| above ₹20,000 | ₹5.00 |

Tickets round stops away from the entry (a little more risk, never less), stop-order triggers past the level, and targets to the nearest tick.
