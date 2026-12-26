# 0144. House prices of countries

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0137 (central banks), ADR-0143 (US house prices)

## Context
House prices follow interest rates, and people in 57 countries ask about them. The Bank for International Settlements (BIS), from which the platform has policy rates and
inflation, publishes them by quarter, some since 1970, also after inflation, under the same terms.

## Decision
- `central_banks_medallion` loads a third file. There is one new fact, `gld_central_banks.fct_country_quarter`: the index, the change in a year, both also after inflation, and how
  far prices after inflation are below their highest quarter. It uses the location dimension that is there, so a house price, a policy rate and inflation of one country are one
  join apart.
- An installation with the earlier version gets the file with its next run. Its Bronze table gets one column, `price_kind`.
- The world is a group in `dim_country`. The BIS's two other groups, advanced and emerging economies, have no ISO code and stay in Bronze.
- **One more check before Gold is written**: the change of a year that the BIS gives has to be that of its index. 49 of 17,674 values differ by more than a tenth of a point.
- The dashboard **Central banks** has a map of the changes after inflation and the prices of the chosen country.

## Alternatives
- A pipeline of its own: it would need a second dimension of the same countries.
- Eurostat's and the OECD's house prices: fewer countries.

## Consequences
- An index says how prices changed, not what a house costs. The BIS chose one series for each country, and they differ: some are of new flats in cities, some of all homes.
- If the BIS is down or changes one file, none of the three is updated. Gold stays as it was.
- **Rollback:** an earlier version sets the rows of the third file aside, with a warning, and does the rest as before. The new table stays and can be deleted.
