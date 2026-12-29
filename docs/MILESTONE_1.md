# Milestone 1: what Faizan can test

| # | Do this | Expect |
|---|---|---|
| 1 | Run `run.bat` | Dashboard opens, status Connected, amber Simulated banner |
| 2 | Look at the two OTC buttons | Locked, and hovering shows why |
| 3 | Switch between EUR/USD and USD/BRL OTC-style | Price, chart and labels change |
| 4 | Wait for a signal (a few minutes) | Direction, countdown, then a highlighted three-second warning |
| 5 | Wait for expiry | Result in Signal history, paper P&L updated |
| 6 | Press Freeze prices | Signals pause and a waiting signal is cancelled |
| 7 | Press Drop connection | It reconnects by itself |
| 8 | Open Confidence test feed | Percentages turn on in about 3 of 4 runs, with reasons. Restart to try again |
| 9 | Type a name, press Start new session | The finished session feeds the leaderboard, ranked from 30 results |
| 10 | Run the `check` command | Deriv connection result and list of real instruments |
| 11 | Set up ntfy or Telegram (ALERTS.md), run `test-alert` | A message arrives and its receipt is printed |
| 12 | Press Run again in Saved replays | "Passed" appears |
| 13 | Add an OTCharts key (PROVIDERS.md), run `providers` | Both OTC pairs are listed. With a live plan the buttons open |
| 14 | Compare the OTC price with the broker's screen | They match closely |

**Not part of Milestone 1:** real trades, and any win-rate or profit target.
