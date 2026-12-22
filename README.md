# NSE Day Trader

**A research-first command-line toolkit for evaluating intraday strategies on Indian equities.**

This project emphasises evidence and risk controls over signal generation. It provides data preparation, strategy evaluation, cost modelling, out-of-sample checks, account-rule replay, forward tracking and a local dashboard. It does **not** place trades; any order remains a manual user decision.

## Research workflow

1. Collect and validate historical bars from the configured data sources.
2. Build a point-in-time trading universe and prepare market sessions.
3. Evaluate the included intraday setups with Indian transaction costs.
4. Separate parameter selection from unseen evaluation data.
5. Test assumptions such as delayed manual entry, slippage and account limits.
6. Forward-track eligible setups and suspend signals when observed results drift beyond configured thresholds.
7. Produce paper-trade tickets, alerts and a local dashboard for review.

## Main capabilities

- Historical and session-level data handling, including validation and resumable downloads.
- Intraday setup definitions and priority selection when several signals compete for limited capital.
- Brokerage, statutory cost and slippage modelling.
- Account-aware risk limits, cool-downs, halts and market-condition filters.
- Forward-test records and drift checks against historical expectations.
- Manual price checks, paper-trade journal and account/capital planning.
- Optional phone notifications and scheduled daily workflow.
- Unit tests for data, signals, costs, risk controls, forward testing and reporting.

## Install

Requires Python 3.10 or newer.

```bash
git clone https://github.com/tanishqtule/nse-day-trader.git
cd nse-day-trader
python -m pip install -r requirements.txt
```

Copy `config.example.json` to a local configuration file and review every setting before running commands. Do not commit personal configuration, broker credentials or API tokens.

Use the CLI help to discover the available commands:

```bash
python scripts/ndt.py --help
```

The detailed operational sequence and command examples are documented in [`SKILL.md`](SKILL.md) and `references/`.

## Project layout

| Path | Responsibility |
|---|---|
| `scripts/ndt/` | Data, setups, execution model, costs, account controls, reporting, dashboard and automation |
| `references/` | Research notes, methodology, data sources, setups and cost assumptions |
| `tests/` | Unit and workflow tests using synthetic fixtures |
| `config.example.json` | Safe example configuration template |
| `SKILL.md` | Operational workflow guide |

## Safety and limitations

This is a research and paper-trading toolkit, not investment advice and not an execution platform. No backtest can guarantee future results. Data vendors can change availability, corporate actions and universe membership can be difficult to reconstruct perfectly, and simulated costs may differ from actual fills. Review the data provenance, broker rules and every configuration value before relying on an output. Never commit broker credentials or private account data.

## Tests

```bash
python -m unittest discover -s tests
```

The test suite covers cost calculations, data parsing, market membership, strategy logic, account controls, forward testing and reporting. Tests use synthetic fixtures; passing tests do not establish profitability.

## Documentation

- [`references/methodology.md`](references/methodology.md)
- [`references/data.md`](references/data.md)
- [`references/costs.md`](references/costs.md)
- [`references/setups.md`](references/setups.md)
- [`references/research.md`](references/research.md)

## License

No `LICENSE` file was present in the supplied archive. Confirm the intended licence before accepting outside contributions or redistributing the code.
