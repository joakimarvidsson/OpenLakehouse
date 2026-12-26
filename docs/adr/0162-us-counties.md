# 0162. People, income, output and house prices of US counties

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0143 (house prices of states and cities), ADR-0161 (storms by county)

## Context
Storms, banks and complaints are known by county or state, but nothing said how many people live there or what they earn. Without that, a ranking of counties shows only where many people live. Three US
agencies publish these figures for every county, in the public domain and as files without a key.

## Decision
- A new plugin `domains/counties` loads four files: income and output from the Bureau of Economic Analysis (BEA), people from the Census Bureau and house prices from the Federal Housing Finance Agency.
- **One layout.** Every file has its own. In Bronze and Silver a row is one figure of one place and year, so a new measure needs no new table. Gold has one row for each county and year.
- **Location dimension.** `dim_county` has the number that all US agencies use (FIPS), with state, region and division. `gld_hazards.dim_place` joins it, so damage per person is one query away.
- **Counties that the BEA only gives together.** Small cities in Virginia belong to no county, and the BEA counts 23 groups of them with the county around them (and one in Hawaii). People, births and moves
  of a group are added up, so a county is there once and all of them add up to the state. The members are in `dim_county` as `part`, and `area_code` says where their figures are.
- **People since the last census are those of the Census Bureau**, which corrects them every March. The BEA takes them over in December.
- **House prices start at 100 in 2000** for every county, as in ADR-0143. For a group, the prices of its largest member stand for all.
- **Checks before Gold is written**: the counties add up to their state and the states to the country, in people, income and output, and the newest year has every state and at least 3,000 counties.

## Alternatives
- The BEA's and the Census Bureau's APIs: they need a key, and terms that a person accepts.
- Unemployment and wages from the Bureau of Labor Statistics: the same.
- Splitting the income of a group by its people: invented figures.

## Consequences
- Figures are by year. Income and output come a year after the people at times, so the newest year can have people only.
- Connecticut replaced its eight counties by nine regions. The old ones end in 2023 and have `is_current = false`.
- Income and output are in dollars of their year. Only `real_gdp_change_pct` is without inflation.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_us_counties`, `slv_us_counties` and `gld_us_counties`. Nothing else reads them.
