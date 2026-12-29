# What each feature is built on

| Feature | Source | How it is used |
|---|---|---|
| Broker connection | Deriv's documented public WebSocket, `websockets` (BSD) | Library, own client |
| Tick stream, reconnection | asyncio, standard exponential backoff with jitter | Own code |
| Candles | Rules seen in nautilus_trader and freqtrade: fixed boundaries, drop incomplete | Idea only, own code |
| Indicators | Standard RSI, EMA, MACD, Bollinger, ATR formulas | Own code, RSI, MACD and Bollinger checked against pandas |
| Confidence | scikit-learn (BSD) logistic regression, Platt scaling | Library |
| Backtest | Next-price entry as in backtesting.py; walk-forward | Idea only, own code |
| Leaderboard | Wilson score interval | Standard formula |
| Paper trading, sessions | SQLAlchemy (MIT) | Library |
| Alerts | Telegram Bot API through httpx (BSD) | Library |
| API and dashboard | FastAPI (MIT), plain HTML and canvas | Library, own page |

No code was copied from another project.
