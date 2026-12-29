# Limits and decisions

## Blocked

* EUR/USD OTC and USD/BRL OTC live prices need an OTCharts key with a live plan. Not run against the real service yet.
* The program's own live connection to Deriv is untested (see BROKERS.md). Run the `check` command.
* The program's own alerts have not reached a real phone yet. The build environment blocks Telegram and ntfy. A real ntfy
  message sent from a separate browser was accepted, which confirmed the service's reply format. Run `test-alert`.
* The files in `deriv_connectivity_tests/` were on your computer and were not reviewed. Findings use the results in the brief.

## Known limits

* No strategy here has shown a profit on real prices. See RESULTS.md.
* Percentages will rarely appear on real feeds, because evidence takes a long time to build.
* The simulated payout of 80% is an assumption. Deriv payouts are quoted live, once per feed selection.
* Paper trades assume an entry at the quoted price with no order delay. Real fills would be worse.
* Backtests assume prices are known at their source time and do not model delivery delay.
* One signal at a time, one instrument at a time.
* A phone or Telegram may receive the three-second alert late because of the network.
* Tested on Linux with Python 3.13. `run.bat` has not been run on Windows.

## Decisions

* **OTCharts was added although it is unofficial**, because it needs no broker login. It is labelled as a relay everywhere.
* **No reverse-engineered brokers.** Unofficial libraries need session IDs or passwords, which the brief rules out.
* **No proxy or VPN tests.** The fault is on Deriv's server, so a new route cannot help.
* **Own Deriv client.** Deriv's Python package points at the dead host.
* **Own small backtester.** Existing ones model positions, not fixed-expiry contracts, and several have restrictive licences.
* **Plain web page instead of Streamlit**, because a page that redraws on each change cannot run a smooth countdown.
* **SQLite** by default. Set `OTC_DB_URL` for PostgreSQL (install its driver first; not tested).
* **n8n** is optional through `OTC_WEBHOOK_URL`.
* **Ties:** a loss under Deriv's rule ("strictly higher"), a refund under the simulated rule.
