# Architecture

```
adapters/ (Deriv, OTCharts, QUOTC, simulator) -> TickValidator -> CandleEngine (5/15/30/60 s) -> Strategy -> Confidence model
                                                                                   |
        dashboard + Telegram/webhook  <-  countdown, alert, paper trade, settlement, database
```

| Module | Job |
|---|---|
| `adapters/base.py` | Feed interface, reconnection with exponential backoff, clock offset |
| `adapters/deriv.py`, `otcharts.py`, `quotc.py`, `simulated.py` | The four feeds |
| `candles.py` | Tick checks and candles |
| `strategies.py` | Indicators and three strategies, shared by live and backtest |
| `confidence.py` | Logistic model, calibration, evidence gate |
| `engine.py` | The live agent |
| `paper.py`, `backtest.py`, `realdata.py` | Settlement rules, backtests, walk-forward |
| `store.py` | Database, statistics, leaderboard |
| `notify.py`, `api.py`, `static/index.html` | Alerts, web API, dashboard |
| `replay.py` | Saved replays: store, repeat, compare |
| `cli.py`, `netcheck.py` | Commands and connection tests |

## Timing of one signal (defaults)

| Time | Event |
|---|---|
| 0 s | A 5-second candle completes and the strategy says UP or DOWN |
| 5 s | Three-second warning on screen, by sound and by Telegram |
| 8 s | Entry: the first price at or after this moment |
| 23 s | Expiry: the last price at or before this moment |

The countdown runs on a monotonic clock. Broker time is measured with nine time requests; if it is not known to within
0.75 s, or the warning would be more than 0.25 s late, the alert is suppressed and the reason is shown. A signal is
cancelled before entry if the feed stops, disconnects, or price moves more than 2.5 ATR. If prices are missing at entry
or expiry, the result is Void and is never guessed.

## Candle rules

Closed candles never change. Late prices are counted and dropped. Up to three empty candles are filled flat and flagged.
After a longer gap or a lost connection, 41 clean candles are needed before the next signal.

## Confidence rules

**First test.** Oldest 60% of outcomes fit the model, the next 20% calibrate it, the newest 20% judge it. Percentages are shown only if
there are 1,500 outcomes with 300 in the final test, calibration error is at most 6%, the model beats a coin flip with
95% confidence, and it is not significantly worse than the plain win rate. Two further calibration tests must pass.

**Second test.** The model is refitted before each of five consecutive later periods and scored only on that period. It must
help in at least four, and overall. This stops one lucky recent stretch from switching percentages on.

**Repeated testing.** It retrains after every 25 paper results, and every retest is another chance to be lucky. Switching on
therefore needs 99% confidence, staying on needs 95%, and runs of similar results count as one piece of evidence.

**Live check.** If at least 50 percentages already shown no longer match results, they are switched off with the reason.

Measured effect of these changes: RESULTS.md.

## Saved replays

Each run stores prices (compressed), settings, a fingerprint of the code, and every trade. The same prices, settings and
code are stored once. `verify` recomputes everything and reports the first difference, damaged data, or changed code.
Prices are kept for all manual runs and the 10 newest automatic ones (`OTC_KEEP_REPLAY_DATA`). Deriv prices are erased
after 24 hours, as its terms require; the results stay.

History from OTCharts arrives as 5-second bars. High and low are used for candles only. Entry and exit use the bar's open or
close, so they are up to 5 seconds off. The saved run says so.

## Settings

All settings are in `otc_agent/config.py`. Put `OTC_` before the name in `.env`. Common ones are in `.env.example`.

## API

`GET /api/state, instruments, candles, signals, performance, leaderboard, model, strategies, replays, replays/{id}, deliveries` ·
`POST /api/instrument {"id"}, /api/session {"profile"}, /api/simulate-fault {"fault"}, /api/replays/{id}/verify, /api/test-alert {"send": true}` · `WS /ws`

There is no login, so it listens only on this computer. Do not expose it to the internet as it is.

## Adding a broker

Subclass `MarketDataAdapter`, implement `instruments()` and `_session()` (and `history()` and `contract()` if
supported), then add it to `Agent.build_adapters()`. Give verified OTC pairs the IDs `otc:EURUSD` and `otc:USDBRL` with
tier `BROKER_OTC`, and the locked buttons become active. Nothing else changes.
