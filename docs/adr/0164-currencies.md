# 0164. What the currencies of the world are worth

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0116 (exchange rates of the ECB by day), ADR-0137 (central banks, from the BIS)

## Context
There were daily rates of about 30 currencies against the euro. Nothing said what happened to the other hundred, and a rate against one currency does not say if a country became expensive.

## Decision
- A second pipeline in `domains/centralbanks`, `currencies_medallion`, loads two more files of the BIS, whose terms are checked in ADR-0137: what a US dollar costs in every currency, and effective
  exchange rates, which compare a currency with those of 64 trading partners, by how much they trade, also after inflation.
- **Months and years only.** The days are a million rows more, and the main currencies are there by day already.
- **One row for each currency.** 23 countries pay with the euro. If the fact had a row for each country, a ranking would show the euro 23 times. `dim_currency` says whose rate stands for a currency,
  `dim_country` who pays with it, and the effective rates are by country, because they differ between countries with the same currency.
- **New units.** Venezuela took six zeros off its currency in 2021, and that is no gain. A currency that is worth five times as much from one month to the next has a new unit, and changes across that are
  empty. No currency ever gained that much in a month.
- **Cheap or expensive.** `real_vs_10y_pct` compares the rate after inflation with its own average of ten years. It says nothing about what a currency should be worth.
- **A check uses the BIS's own figures**: the average of twelve months has to be its rate of the year. If more than 1% of the years differ, the run stops and Gold stays as it was.

## Alternatives
- The rates of the IMF: its terms restrict commercial use.
- Market data of a vendor: not free, or not to be stored.

## Consequences
- Some countries report months late, or stopped. `dim_currency.last_month` says until when, and the dashboard shows the month before the newest one.
- Before 1999 the euro is the unit before it, and a country that took the euro has its whole history in euros.
- Official rates are not always what people pay: in some countries there is a black market.
- **Rollback:** go back to the version before. The schemas `brz_currencies`, `slv_currencies` and `gld_currencies` can be deleted.
