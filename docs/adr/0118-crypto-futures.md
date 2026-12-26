# 0118. Daily prices and funding of crypto futures from Hyperliquid

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0023 (crypto is analytics only), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for market data of the exchange Hyperliquid. Its [public address for information](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint)
needs no key. ADR-0023 rules out placing orders and access to wallets.

## Decision
- **Read only.** The plugin sends questions to one address, `/info`. That address cannot place orders. There is no code for a key, a wallet or a trade, and a test
  checks which addresses and questions are used.
- **The most traded coins of the last 24 hours**, 10 by default, or the coins that are named. Ninety days of prices and hourly funding rates.
- **Gold is a star schema.** `gld_crypto.fct_coin_day` has prices, volume, returns, volatility and the funding rate of each day. `gld_crypto.dim_coin` has every
  coin of the exchange, also those that left it.
- **Only days that are over**, so a price never changes afterwards.
- **Days without a trade are set aside.** The exchange fills them, and the years before it opened, with prices from elsewhere.
- **Funding rates that are known are not loaded again**, because they never change. The first run takes about two and a half minutes for 10 coins, the next ones seconds.
- **Below the limit.** The exchange gives an address [1,200 points a minute](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits);
  the pipeline spends 900 and then waits.
- **No recorded prices in the repository.** We found no licence that allows copying the data to others. So the tests use a few answers that were written by hand, with
  prices such as 100 and 120, and a weekly workflow asks the exchange itself and keeps nothing. No pipeline writes made-up rows into an installation.

## Alternatives
- The exchange's archive of all trades: complete, but the reader pays for the transfer.
- Several exchanges through one client library: more coins, but a large dependency, and terms to check for each exchange.

## Consequences
- The pipeline needs access to `api.hyperliquid.xyz`. `OLH_HYPERLIQUID_URL` names a mirror. Whoever runs it checks the exchange's terms for their own use and country.
- A choice by today's volume leaves out coins that lost their traders, so past returns of the chosen coins look better than they were. Name the coins for research.
- This is information, not advice.
- **Rollback:** delete the schemas `brz_crypto`, `slv_crypto` and `gld_crypto`. Nothing else reads them.
