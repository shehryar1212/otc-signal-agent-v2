# Broker and data-source evidence

Checked 26 December 2026. **Update, 28 December:** Pocket Option does offer USD/BRL OTC, and third-party services now sell
broker OTC prices without a login. See PROVIDERS.md.

## Why the earlier tests failed

`ws.derivws.com` returns Cloudflare 1016 (origin DNS error) from an independent cloud network as well
(13:51 UTC, Ray ID a7008f1ebb171254). Cloudflare itself cannot find Deriv's server behind that name, so the cause is
on Deriv's side. DNS changes, WARP, VPNs or proxies cannot fix it. Deriv says it is retiring the Legacy API
(https://legacy-api.deriv.me/updates). Its Python package `python-deriv-api` 0.1.6 (last release August 2023) still
defaults to the dead host.

**Replacement:** `wss://api.derivws.com/trading/v1/options/ws/public`, public and without login.

## What Deriv's new API actually returned

Sent through Deriv's own API Playground, 13:48 to 13:50 UTC:

| Request | Reply |
|---|---|
| `active_symbols` | Full list received. EUR/USD is listed as `frxEURUSD`, market `forex`, closed for the weekend. **No USD/BRL. No OTC currency pair.** Symbols starting `OTC_` are stock indices |
| `contracts_for frxUSDBRL` | Error `OfferingsInvalidSymbol` |
| `contracts_for frxEURUSD` | Rise/Fall available, **shortest duration 15 minutes** |
| `proposal`, EUR/USD | Market closed, opens 28 December 00:00 |
| `proposal`, Volatility 100, 15 seconds, $10 | Accepted. Pays $18.87 back, so 53.0% wins are needed to break even |
| `ticks` and `ticks_history`, Volatility 100 | Live, one price every 2 seconds |

**Not tested:** this program's own connection to Deriv. The build environment blocks that host, so the adapter was
tested against a local server that sends the same message shapes. Run the `check` command to confirm it on your computer.

## Comparison

| | Official API | EUR/USD OTC | USD/BRL OTC | Seconds-long contracts | Verdict |
|---|---|---|---|---|---|
| **Deriv** | Yes, public market data | No | No | Yes, on synthetic indices only | **Selected** |
| Pocket Option | No. Its own blog says it offers no direct API access | On its platform | On its platform | Yes | Blocked: needs a copied session ID |
| Quotex | None found | Platform only | Not verified | Yes | Blocked, same reason |
| IQ Option | None found; community libraries log in with account passwords | Platform only | Not verified | Yes | Blocked, same reason |

* OTC prices are made by each broker. IQ Option says its OTC prices come from its own algorithms, and Pocket Option's
  agreement says other companies' quotes do not count in disputes. One broker's OTC price cannot stand in for another's.
* Pocket Option's agreement lets it cancel trades made with "unauthorized bot software".
* Deriv's API terms allow feed data to be cached for 24 hours at most. This program keeps Deriv prices in memory and
  erases stored entry and exit prices after 24 hours. Results are kept.
* Not checked: whether binary options are legal for Faizan or his users where they live. That needs local advice.

## How the OTC pairs could be unlocked

0. Added on 28 December: use an OTCharts key (PROVIDERS.md).
1. Faizan gets written permission and documented API access from the broker he uses; then one adapter file is added.
2. Faizan accepts Deriv's 24/7 synthetic indices instead.

Sources: developers.deriv.com/llms.txt, deriv.com/terms-and-conditions/api-users, pocketoption.com/en/public-offer,
pocketoption.com/blog/en/?p=312380, blog.iqoption.com (OTC trading article)
