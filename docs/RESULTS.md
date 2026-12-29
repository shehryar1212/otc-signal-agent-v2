# Results

Backtests measured on 26 December 2026 and repeated on 28 December with identical trades. Confidence and tests: 28 December.

## Does any strategy make money?

**Not on this evidence.** Three strategies with 16 settings in total were compared by walk-forward testing: settings are
chosen on past data and scored only on later data. An 80% payout is assumed, so 55.6% wins are needed to break even.

### Real recorded prices (ordinary forex, not OTC)

| Data | Trades | Win rate | 95% range | Profit per stake | Proven above break-even |
|---|---|---|---|---|---|
| AUD/USD ticks 2020, 5s candles, 15s expiry | 157 | 53.1% | 45.0% to 60.9% | -4.2% | No |
| AUD/USD ticks 2020, 15s candles, 30s expiry | 155 | 42.6% | 34.9% to 50.6% | -22.3% | No |
| AUD/USD ticks 2020, 30s candles, 60s expiry | 99 | 44.2% | 34.6% to 54.2% | -19.6% | No |
| GBP/USD 1-minute Feb 2012, 60s candles, 60s expiry | 270 | 55.7% | 49.7% to 61.6% | +0.2% | No |
| GBP/USD 1-minute Feb 2012, 60s candles, 300s expiry | 220 | 53.2% | 46.6% to 59.7% | -4.3% | No |
| USD/JPY 1-minute Feb 2013, 60s candles, 60s expiry | 1157 | 53.5% | 50.6% to 56.4% | -3.6% | No |
| USD/JPY 1-minute Feb 2013, 60s candles, 300s expiry | 514 | 52.8% | 48.5% to 57.1% | -4.9% | No |

None is proven above break-even. This is not EUR/USD, USD/BRL or OTC data; it is the real recorded data that was reachable
(TrueFX 2020, FXCM 2012 and 2013).

### Generated prices

| Data | Trades | Win rate | 95% range | Profit per stake | Proven above break-even |
|---|---|---|---|---|---|
| EUR/USD OTC-style (random) | 3411 | 47.9% | 46.2% to 49.6% | -13.2% | No |
| USD/BRL OTC-style (random) | 3714 | 48.7% | 47.1% to 50.3% | -12.3% | No |
| Confidence test feed (planted pattern) | 606 | 69.1% | 65.3% to 72.7% | +23.6% | **Yes** |

The random feeds show no edge, which is correct. The last row has a pattern put there on purpose, so its result says
nothing about real trading. A further check of about 165,000 random-price trades gave 50.4%, 49.9% and 49.9% for the three
strategies, all within chance of 50%, so the backtester does not favour either side.

## Confidence engine (planted-pattern feed)

686 unseen outcomes: Brier 0.238 (coin flip 0.250), log loss 0.668 (coin flip 0.693),
calibration error 2.6%, accuracy 60.6%, precision 60.6%, recall 100.0%.
No real feed has enough outcomes yet to be scored.

### Old and new validation on the same generated prices

Each run starts as the live agent does, then retrains 40 times as 1,000 more results arrive.

| | Old, at start | Old, at any time | New, at start | New, at any time |
|---|---|---|---|---|
| No pattern: percentages shown wrongly (60 runs) | 1 | **11** | 0 | **0** |
| Real pattern: percentages shown (30 runs) | 27 | 30 | 23 | 30 |

The old version looked safe at start but was wrong in 11 of 60 longer sessions. The price of the fix is that a real pattern is
sometimes recognised a little later. 0 of 60 still allows a true rate of up to about 6%.

## Live paper-trading session (simulated prices, 3 feeds, 30 minutes each)

| Feed | Signals | Won | Lost | Cancelled | Paper P&L ($10 stake) |
|---|---|---|---|---|---|
| EUR/USD OTC-style | 5 | 1 | 4 | 0 | -32 |
| USD/BRL OTC-style | 11 | 6 | 4 | 1 | +8 |
| Confidence test feed | 7 | 4 | 2 | 1 | +12 |

These samples are far too small to judge a strategy. They show that the pipeline works: every stored result was
recomputed from its stored prices and matched.

## Timing

| Measure | Result |
|---|---|
| Three-second warning, error inside the program | about 1 ms typical, 2.2 ms worst of 23 |
| Signal calculation | under 3 ms (95th percentile) |
| Message to a local Telegram stand-in | 3 to 5 ms typical |
| Real Telegram or ntfy delivery | Not measured. `test-alert` and the dashboard show it |
| Deriv feed delay | Not measured. The dashboard shows it once connected |

## Automated tests: 86 passed, 0 failed

The original 46 pass unchanged. The 40 new ones cover both OTC providers from connection to settled trade, saved replays
including damaged data, the new confidence rules, and alert retries and receipts.

A fault found on the way and fixed: when the entry price arrived just before the local timer, the trade was lost and the feed
restarted. Feeds stamped in whole seconds, including Deriv, could trigger it.

Covers candles, late, duplicate, missing and bad prices, look-ahead, settlement, calibration, the leaderboard, alerts,
the API, frozen feeds, disconnection and reconnection, late alerts, an uncertain clock, crash recovery, and a complete
run on Deriv-format messages from a local server. Also passed after a clean install in a new Python environment.
