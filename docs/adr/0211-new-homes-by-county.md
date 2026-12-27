# 0211. New homes by county and state

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0011 (contracts), ADR-0143 (house prices), ADR-0162 (US counties), ADR-0188 (county profiles)

## Context
The platform had the prices of homes, and not how many are built. "Which counties build the most", "are apartments replacing houses" and "is building falling this year" had no answer. The Census Bureau asks 20,000 offices for the permits they gave and publishes them every month, two months after at the latest. That is also one of the newest figures that exist for a county.

## Decision
- A plugin `domains/homes` loads the Building Permits Survey: each year for counties since 1990 and for states and the country since 1980, and the months so far of the newest year.
- **Whole years and the year so far are different tables.** `fct_county_year` has whole years only. `fct_county_this_year` has the months until `month_end` against the same months of the year before. In one table, the newest year would look like a crash.
- Counties and states come from different files. The run stops when states do not add up to the country, or counties differ from it by more than 0.01% for whole years since 2004, and 5% before and for the months so far, where the files themselves differ.
- Numbers of offices that belong to no county count for the state only. Puerto Rico and the islands are in Silver, not in Gold.
- Names of counties are written as in the other tables, because the Bureau writes them in different ways and cuts long ones.
- `estimated_pct` says how much the Bureau estimated for offices that did not answer.
- The county profiles get one more figure: new homes in five years for 1,000 people.

## Consequences
- On 2026-12-27: 86 files in 7 seconds, 3,096 counties. 1,478,000 homes in 2024, as the Bureau says, and 1,282,057 from January to November 2026, 2.0% fewer than a year before.
- A permit is not a finished home. Most are started soon after, some never.
- A county without a row has no office that gives permits. It can have new homes.
- `value_usd` is the cost of building as told for the permit, without the land. It is not a price.
- Pages of files of the Bureau are now read in one place (`pipelines/download.py`, `listing`), for this plugin and that of businesses.
