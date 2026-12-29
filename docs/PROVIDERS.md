# OTC price providers

Checked 28 December 2026. "Tested" says exactly what was and was not run.

| | EUR/USD OTC | USD/BRL OTC | Whose price | Cost | In this program |
|---|---|---|---|---|---|
| **OTCharts** | Yes | Yes (Pocket Option, IQ Option) | The broker's, relayed by a third party | Free: saved replays only. Live: from $15 a month | **Yes, unlocks both locked buttons** |
| **QUOTC** | Yes | No | Its own. No broker trades on it | Free 14-day test key, then $500 a month | Yes, `quotc:EURUSD` |
| Deriv | No | No | Ordinary forex and synthetic indices | Free | Yes, as before |
| OTC Market API | Claimed | Not checked | Unknown | From $100 | **Rejected** |
| Unofficial Pocket Option and Quotex libraries | Yes | Not checked | The broker's | Free | Rejected: they need your session ID or password |
| Twelve Data | Ordinary forex only | Ordinary forex only | Bank market | Live needs a paid plan for most pairs | Not added: not OTC |

**OTC Market API was rejected** because it advertises candles two periods ahead of the broker's chart and does not explain
how. Nobody can deliver future prices. It also names no company behind it.

## What was tested

| | Result |
|---|---|
| OTCharts server | Answers. Without a key it returns its documented "send a key" error |
| OTCharts symbol list | Shows `EURUSD_otc` and `USDBRL_otc` for Pocket Option |
| Pocket Option's own asset page | Lists both pairs as open, 72% and 92% payout at 12:11 (UTC+2) on 28 December |
| Pocket Option's agreement | Equal entry and exit prices are refunded. The program settles ties that way |
| QUOTC documentation | Read in full, including its message format and 58-pair list |
| This program's two adapters | Tested against local servers that speak the documented formats |
| **Real prices through this program** | **Not tested. It needs your key** |

## Set up OTCharts (EUR/USD OTC and USD/BRL OTC)

1. Make an account at otcharts.com, choose the **Pocket Option** book and create a key.
2. Put it in `.env`: `OTC_OTCHARTS_KEY=otc_live_...`
3. Run `python -m otc_agent providers`. It checks access, prices, speed, delay and payout, and saves `results/providers.json`.
4. With a free key, judge the strategy on real OTC history before paying: `python -m otc_agent replay run otc:EURUSD`
5. With the Lite plan or higher, set `OTC_INSTRUMENT=otc:EURUSD` or press the button on the dashboard.
6. **Compare the price with your broker's screen for a few minutes.** Only you can do this check.

For another broker set `OTC_OTCHARTS_VENUE` to `quotex`, `iq` or `binodex`. Results from different brokers are never mixed.

History decides how soon percentages can appear. Free and Lite give about 6 hours of 5-second bars, roughly 100 to 200
results. 1,500 are needed. The Build plan ($49) gives about a month: set `OTC_OTCHARTS_HISTORY_BARS=500000`.

## Set up QUOTC (EUR/USD, free for 14 days)

1. Make an account at quotc.net and create a test key for your computer's public IP address.
2. Put it in `.env`: `OTC_QUOTC_KEY=qtc_...`, then run `python -m otc_agent providers`.

Good for proving that the live pipeline works. It does not predict any broker's price.

## Know before you pay

* OTCharts is not affiliated with the brokers and does not say it has their permission. It can stop without notice.
* It takes crypto only, gives no refunds, names no company, and forbids passing its feed on to others.
  **If Faizan plans to send signals to customers, ask OTCharts in writing first.**
* It does not publish its delay. The `providers` command measures it.
* Pocket Option may cancel trades made with "unauthorized bot software". This program never places trades.

Sources: otcharts.com/api, /pricing, /symbols, /terms, /pocket-option-api · github.com/otcharts/otcharts-python ·
quotc.net/en/api-documentation, /en/page/project-rules · otcmarketapi.com/api-documentation.html ·
pocketoption.com/en/assets-current, /en/public-offer · twelvedata.com/docs/websocket/ws-real-time-price
