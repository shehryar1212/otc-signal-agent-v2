# Existing projects

"Read" means the source was downloaded and relevant parts read. "Page only" means just its web page or search listing was seen.
Dates are the last commit unless noted.

| Project | Last activity | Licence | Checked | Useful for | Limits |
|---|---|---|---|---|---|
| [BinaryOptionsTools-v2](https://github.com/ChipaDevTeam/BinaryOptionsTools-v2) | 2026-12-09 | Custom, personal use only | Read | Shows Pocket Option streams `EURUSD_otc` | Unofficial; needs a session ID or account password; commercial use not covered. **Not used** |
| [python-deriv-api](https://pypi.org/project/python-deriv-api/) | Release 2023-08-30 | MIT | Read | Request ID pattern | Defaults to the retired host |
| [nautilus_trader](https://github.com/nautechsystems/nautilus_trader) | 2026-12-26 | LGPL-3 | Read | Time-bar design; recorded forex test data | Far larger than needed |
| [freqtrade](https://github.com/freqtrade/freqtrade) | 2026-12-26 | GPL-3 | Read | Dropping incomplete candles, warm-up count | Crypto exchanges; GPL |
| [backtesting.py](https://github.com/kernc/backtesting.py) | 2026-08-05 | AGPL-3 | Read | Next-open entry to avoid look-ahead | No fixed-expiry contracts; AGPL |
| [ta](https://github.com/bukosabino/ta) | 2026-03-18 | MIT | Read | Indicator definitions | Not needed for five indicators |
| [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) | 2026-12-24 | GPL-3 file at top level | Read (licence only) | Telegram | One HTTP call is enough here |
| [lightweight-charts](https://github.com/tradingview/lightweight-charts) | 2026-12-18 | Apache-2.0 | Read (licence only) | Better charts later | Not needed yet |
| [FX-1-Minute-Data](https://github.com/philipperemy/FX-1-Minute-Data) | 2025-05-04 | Apache-2.0 | Read (file list) | Long EUR/USD history for later tests | Downloads from a site blocked in the build environment |
| [binary_options_bot](https://github.com/alexisselorm/binary_options_bot) | Unknown | Unknown | Page only | Rules plus ML on Deriv | Not inspected |
| [quotex candle prediction bot](https://github.com/reddy-eimann/quotex-python-candle-prediction-bot) | Unknown | Unknown | Page only | None | One commit, advertises an agency |
| [intelligent-trading-bot](https://github.com/asavinov/intelligent-trading-bot) | Unknown | Unknown | Page only | ML pipeline ideas | Not inspected |

None of these projects' own test suites were run. The build environment's safety check blocked running their code.

## Claimed win rates

Pages found during the search advertise 71%, 84.6% and 87%. None was reproduced here, and none should be trusted without
data. For scale: at an 80% payout, 55.6% is needed to break even, and about 1 in 17 coin-flip strategies shows 70% or better over 20 trades.

Not covered: Kaggle, Hugging Face, Reddit, YouTube and TradingView scripts. The search tool was used on brokers and GitHub first.
