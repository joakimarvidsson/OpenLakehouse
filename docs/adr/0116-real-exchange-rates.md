# 0116. Real exchange rates instead of generated market prices

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0011 (Pandera contracts), ADR-0013 (pipeline plugins)

## Context
`markets_medallion` made up its prices. The maintainer asked for real data only. The data has to be free to use and to copy for everybody, because the
repository is public and records some of it for tests. We found no such source of daily share prices: exchanges and vendors license them.

## Decision
- **Source:** the euro foreign exchange reference rates of the European Central Bank, 29 currencies, one rate each working day, back to 1999. The ECB
  allows [free reuse](https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html) of its statistics when it is named as the source and changes are
  said. The tables name it, and say that the features are calculated. No key is needed.
- **A symbol is EUR and the currency**: `EURUSD` is the price of one euro in US dollars. `gld_markets.dim_symbol` has the name and the region.
- **Names stay.** Pipeline, tables and the columns that have a value keep their names, because versions 1.x stay compatible. So `ohlcv_daily` is a daily
  table with only a close. A new installation does not get columns without values (open, high, low, volume, `dollar_volume`, `range_pct`, sector,
  exchange). An existing one keeps them, empty from now on. Training skips feature columns that have no value at all.
- **Old schedules keep working.** `symbols` is now how many currencies, the most traded first. `seed` and `inject_errors` are accepted and do nothing.
- **The first run removes the generated rows** from Bronze, Silver and the rejects, by their source and their made-up symbols, after the ECB has
  answered. Gold is rebuilt from Silver.
- **Tests use real rates**, half a year of 15 currencies recorded from the ECB. A weekly workflow runs the pipeline against the ECB itself.

## Alternatives
- A new pipeline with new names: cleaner, but it breaks dashboards, metrics, models and schedules that read the old tables.
- US Treasury yields or energy prices (public domain): fewer series, and not prices of comparable things, so ranks across them mean little.
- Share prices with a user's own key for a vendor: possible later as a connector. It cannot be the example that works without an account.

## Consequences
- The pipeline needs access to `data-api.ecb.europa.eu`. `OLH_RATES_URL` names a mirror. Without it, a run fails and changes nothing.
- Models trained on generated prices are still registered. Train them again: the old ones know nothing about exchange rates.
- **Rollback:** each table keeps its snapshots until they expire, so go back to the one before the first run. Reverting the change brings the generator back.
