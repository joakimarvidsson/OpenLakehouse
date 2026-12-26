# 0152. Open interest of every coin, and funding at other exchanges

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0118 (crypto futures), ADR-0023 (crypto is analytics only)

## Context
The crypto pipeline knows prices and funding of the most traded coins. Two things that people look at first were missing: how much money is in open futures, and whether a rate is unusual
or the same everywhere. Hyperliquid answers both with one question each, for all coins, without a key. It answers only for now: there is no history to ask for.

## Decision
- Each run also keeps what the exchange says about now. `gld_crypto.fct_coin_snapshot` has the open interest, price and volume of every coin that is traded, one row for each day.
  `gld_crypto.fct_venue_funding` has the next funding rate of a coin at Hyperliquid, Binance and Bybit. Both join to `dim_coin`.
- The history starts with the first run. The pipeline's daily refresh builds it, and a second run on a day takes the place of the first.
- The exchanges pay every hour, every 4 or every 8 hours, so `funding_rate_yearly` is the figure to compare. For about one in ten coins Binance's interval is not delivered: then the
  yearly rate is empty, not guessed.
- The change of a day is empty when the day before was not loaded.

## Alternatives
- The exchange's archive of every asset in its storage: updated about once a month, and the reader pays for the transfer.
- Asking Binance and Bybit themselves: two more sources with terms of their own, and refused in some countries.

## Consequences
- A missed day stays missing.
- Tests use rows that were written by hand, because the exchange publishes no licence to copy its data. A weekly check asks the exchange itself.
- **Rollback:** go back to the earlier version. The two tables stay and can be dropped; the added columns in `brz_crypto.coins_raw` are empty for the old version.
