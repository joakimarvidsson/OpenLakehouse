# 0240. Population of the world to 2100

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0125 (countries of the World Bank), ADR-0203 (country profiles)

## Context
`gld_countries` has the population of each country in the past, by one number for each year. "How many people will live in Nigeria in 2050", "which countries shrink" or "how old will Japan be" had no answer. The United Nations publish exactly that in the World Population Prospects, the forecast that most others use.

## Decision
- `domains/population` loads the newest edition: 237 countries and areas, regions, their parts, income groups and the world, for each year from 1950 to 2100. Later editions are found by themselves.
- **The limits stand beside each forecast.** `population_low_95` and `population_high_95` are in the same row as the most likely number, so an answer can say how sure it is. For Nigeria in 2100 they are 256 million and 1.14 billion around 477 million.
- **`is_forecast`** marks where the estimates end (2023 in the edition of 2024).
- **One row for each area** in `fct_area`: now, in 1950, 2050 and 2100, the year with the most people, and the year from which more die than are born. "Now" is the year of the run.
- Scenarios have names in words ("fewer births", "no migration") and not those of the UN ("Low", "Zero migration").
- Groups of the UN's own work, such as "Land-locked developing countries", and the Americas, which overlap two regions, are left out.
- The files are large, so they are read only when their date or size changed.

## Checked
On 2026-12-28: 1,085,425 rows in 16 seconds. The countries add up to the world, and the ages to all people, within 0.1% in each year. The world has 8.30 billion people in 2026, 9.66 in 2050 and the most, 10.29, in 2084. Japan had the most in 2009, China in 2021.

## What it cannot say
- The edition is of July 2024: what happened since is not in it, and "now" is a forecast too.
- Numbers for the past differ a little from those of the World Bank and of national offices.
- The limits hold if the past is a guide to the future. A war or an epidemic is not in them.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_population`, `slv_population` and `gld_population` can be deleted. Nothing else reads them.

## Alternatives considered
- The UN's data portal with its API: asks for a token for each user.
- The projections of the World Bank or the US Census Bureau: without limits, or built on those of the UN.
