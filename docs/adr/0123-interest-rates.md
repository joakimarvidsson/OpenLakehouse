# 0123. Interest rates of US government bonds from the US Treasury

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0116 (exchange rates), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for more real sources of financial data. What US government bonds pay is the base for the price of almost everything else. The US Treasury
publishes it each working day since 1990 for up to 14 maturities, and since 2003 also above inflation
([daily rates](https://home.treasury.gov/resource-center/data-chart-center/interest-rates)). It needs no key.

## Decision
- **One file for each year and kind of rate.** The first run loads everything, 66 small files in a few seconds. Later runs load the year before the newest rate and this
  year, because a year can have corrections. `from_year` asks for more.
- **Gold is a star schema with one summary.** `gld_yields.fct_rate_day` has each rate with its changes in basis points, and joins to `gld_yields.dim_maturity`.
  `gld_yields.fct_curve_day` has one row a day: the main rates, the distance between them, whether the curve is inverted, and expected inflation, which is the rate minus
  the rate above inflation.
- **A new maturity needs no release.** The Treasury added a bill of 1.5 months in 2025. The name of a column is read, not looked up in a list.
- **An empty cell is no mistake.** Some bonds were not sold for years, such as the one of 30 years from 2002 to 2006. Changes never reach over such a gap.
- **A past year without rates stops the run**, and Gold stays as it was. For the year that has just begun it is normal.

## Alternatives
- The Federal Reserve's H.15 or FRED: the same rates, taken from the Treasury, and FRED's interface needs a key.
- Rates of the euro area from the European Central Bank: a good next step, in the same tables as another curve.

## Consequences
- The pipeline needs access to `home.treasury.gov`. `OLH_TREASURY_URL` names a mirror.
- The rates are the Treasury's estimates for a new bond at the end of the day, not prices of trades.
- **Rollback:** delete the schemas `brz_yields`, `slv_yields` and `gld_yields`. Nothing else reads them.
