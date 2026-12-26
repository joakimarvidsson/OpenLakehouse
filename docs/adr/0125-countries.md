# 0125. Countries of the world with yearly figures from the World Bank

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0122 (farm goods), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for real data with a location dimension in Gold. The weather has one for US cities, and the farm goods one with the countries of the USDA. There was
none with every country, its region, its income and its coordinates, which other data can join to.

## Decision
- **27 figures of every country for each year since 1960** come from the World Bank's [World Development Indicators](https://datatopics.worldbank.org/world-development-indicators/),
  without a key: population, economic output, inflation, debt, life expectancy, energy and more. `indicators.py` lists them. Adding one takes one line.
- **`gld_countries.dim_country` is a location dimension** with ISO codes, region, income group, capital and coordinates. Farm goods join to it with
  `gld_agriculture.dim_country.iso3`.
- **The facts come in two shapes.** `fct_country_indicator` has one row for each figure, country and year, with the change and the place among all countries.
  `fct_country_year` has one row for each country and year with a column for each figure, which is what people and assistants ask for.
- **Groups stay, and are marked.** The World Bank counts 79 groups, such as "World", among its countries. `is_group` says so, and the ranks leave them out.
- **Every figure has a range of what can be true.** In the edition of December 2026, 132 of about 290,000 values are impossible, such as a debt of Somalia of 1,220,628% of its
  economy. They are set aside with the reason. Values that are only unusual stay, such as an inflation of 65,374% in Venezuela.
- **An edition is stored once.** The World Bank says from which day it is. Silver and Gold follow the newest one.
- **A scatter plot says which point is which.** The first text of a row that the chart does not show otherwise is in the tooltip.

## Alternatives
- The file with all 1,500 figures: 270 MB unpacked for 27 of them.
- Coordinates of the borders for a map: another source and another licence. The capital's coordinates are enough for a start.

## Consequences
- The pipeline needs access to `api.worldbank.org`. `OLH_WORLD_BANK_URL` names a mirror.
- Names and regions are the World Bank's. It has no figures for Taiwan.
- All 27 figures are under CC BY 4.0, and the table comments name the source. The World Bank also has figures that belong to others, such as military spending, which are
  left out. The weekly test checks the licence of each figure.
- **Rollback:** delete the schemas `brz_countries`, `slv_countries` and `gld_countries`. Nothing else reads them.
