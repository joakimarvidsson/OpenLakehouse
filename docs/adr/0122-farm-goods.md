# 0122. Harvests, trade and stocks of farm goods from the USDA

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0121 (commodity prices), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for more real sources, and for a location dimension in Gold. The US Department of Agriculture estimates how much of about 60 farm goods each
country grows, uses, trades and stores, for each market year since 1960
([Production, Supply and Distribution](https://apps.fas.usda.gov/psdonline/app/index.html#/app/downloads)). It is one zipped file without a key.

## Decision
- **The whole file is read, the years from `from_year` on are stored** (2000 when not given), about 920,000 rows in a few seconds. The size after unpacking has a limit.
- **Every edition stays in Bronze, once.** The digest of the file says whether an edition is loaded already. Silver and Gold follow the newest, because every edition
  corrects earlier years.
- **Gold is a star schema.** `gld_agriculture.fct_product_country_year` has one row for each good, country and market year, all in tonnes: bags of coffee and bales of
  cotton are converted. `gld_agriculture.dim_country` has the name, the ISO code and the region. `gld_agriculture.dim_product` has the group.
- **The USDA's country codes are not ISO codes** (`AU` is Austria, `CH` is China), so the plugin has a table for all of them. An unknown country is loaded with the
  region "Other", and the run says so.
- **It joins to the prices.** `dim_product.price_commodity` names the series of the World Bank for the same goods.
- **A balance has to add up.** Stocks, harvest and imports must equal what was used, exported and stored, within 1%. On 2026-12-26, 12 of 67,970 balances broke a rule
  and were set aside. A run that would lose 5% or more stops, and Gold stays as it was.
- **Living animals are left out**, because they are counted in heads.

## Alternatives
- The USDA's interface for this data: needs a key for each user and one request for each good and year.
- FAOSTAT of the United Nations: more goods, but a year or two behind and without stocks and forecasts.

## Consequences
- The pipeline needs access to `apps.fas.usda.gov`. `OLH_USDA_PSD_URL` names a mirror.
- The newest market years are forecasts. A market year starts with the harvest, so it differs by good and country.
- A few goods of Argentina and Brazil are there twice, once by their own market year. `dim_product.is_local_year` marks the second ones, for sums over goods.
- **Rollback:** delete the schemas `brz_agriculture`, `slv_agriculture` and `gld_agriculture`. Nothing else reads them.
