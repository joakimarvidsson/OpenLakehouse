# 0121. Monthly commodity prices from the World Bank

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0120 (futures positions), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for more real sources, like the public financial datasets. The World Bank publishes the prices of about 70 raw materials for each month since
1960 as a workbook, the [Pink Sheet](https://www.worldbank.org/en/research/commodity-markets). It needs no key.

## Decision
- **The page leads to the workbook**, because the address of the workbook changes with the edition. The newest one is loaded as a whole, about 50,000 prices in a second.
- **Every edition stays in Bronze, once.** An edition corrects earlier months, so Silver and Gold follow the newest, and Bronze can answer what was known before.
- **Gold is a star schema.** `gld_commodities.fct_commodity_month` has the price, the changes to the month and the year before, and an index with 2010 as 100, so that oil
  and gold fit in one chart. `gld_commodities.dim_commodity` has the group, the unit and the World Bank's description of what exactly is priced, and when that changed.
- **It joins to the futures.** `dim_commodity.futures_market_code` names the market of the same goods in `gld_positions.dim_market`, for 17 commodities.
- **Mistakes of the workbook are set aside.** The edition of December 2026 has four cells with `#VALUE!` and four prices of 0 for one kind of rice. A dash for "no
  price" is no mistake. A run that would lose more than 5% of the prices stops, and Gold stays as it was.
- **A new series needs no release.** It gets a key from its name and the group "Not classified", and the run says so.
- **`openpyxl` reads the workbook.** It is under the MIT licence. DuckDB's extension for workbooks would be downloaded at run time, which fails in a closed network.

## Alternatives
- Energy stocks and prices from the US Energy Information Administration: its site refused our program, and its interface needs a key for each user. Later, as a connection.
- The International Monetary Fund's prices: fewer series, from 1990.

## Consequences
- The pipeline needs access to `www.worldbank.org` and `thedocs.worldbank.org`. `OLH_COMMODITIES_URL` names a mirror, of the page or of the workbook.
- Some series changed their quality or port over the years. The description says when. A jump in such a month is no market move.
- **Rollback:** delete the schemas `brz_commodities`, `slv_commodities` and `gld_commodities`. Nothing else reads them.
