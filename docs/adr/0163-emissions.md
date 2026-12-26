# 0163. CO2 and greenhouse gases of every country since 1750

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0125 (countries of the World Bank), ADR-0135 (electricity)

## Context
The World Bank gives one figure of CO2 for each country and year. It does not say from what fuel, who consumes the goods, or what all gases did to the climate. The Global Carbon Budget does, and Our World
in Data puts it into one file with the gases and the warming of Jones et al. Both are CC BY 4.0 and need no key.

## Decision
- A new plugin `domains/emissions` loads that file. Bronze has only the columns of these two sources and the people. The columns of energy and output have other terms and are left out.
- **Location dimension.** `dim_area` has 221 countries by their ISO code, the EU, the world, and international ships and planes, which belong to no country. `kind` tells them apart, so nobody ranks the
  world among the countries. It joins `gld_countries.dim_country`. Kosovo has no ISO code and gets the one of the World Bank.
- **Other groups stay in Bronze**: continents, income groups and the regions of the sources overlap with each other. A group is a query with the regions of `dim_country`.
- **Tonnes.** The file is in million tonnes. Gold is in tonnes, as the other tables are in whole units.
- **Checks before Gold is written**: countries, ships and planes add up to the world in every year, the fuels to the total, and the newest year has at least 200 countries.

## Alternatives
- The workbooks of the Global Carbon Project: the same figures, in tonnes of carbon, with names instead of codes and a new address each year.
- The dashboards of the EU (EDGAR): also open, but without consumption and nothing before 1970.

## Consequences
- The newest year has CO2 only. Consumption, methane and warming follow a year later, so columns are empty there.
- Emissions of a country are those within today's borders, also for the time before.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_emissions`, `slv_emissions` and `gld_emissions`. Nothing else reads them.
