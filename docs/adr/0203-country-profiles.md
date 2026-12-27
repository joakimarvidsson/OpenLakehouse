# 0203. A profile of every country across domains

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0134 (joins between domains), ADR-0188 (county profiles), ADR-0198 (company profiles)

## Context
Seven pipelines know something about the same countries: the World Bank's indicators, electricity, CO2, debts, interest rates and house prices, US Treasuries held and AI models. "Which rich countries have clean electricity and
little debt" or "which countries are like Portugal" needs all of them, each with another year, another key and countries that are missing. ADR-0188 solved this for counties of the USA, and ADR-0198 for companies.

## Decision
- A pipeline `country_profiles` in `domains/places`. It loads nothing itself and builds `gld_country_profiles` from the Gold tables of the others.
- **One row for each country** in `fct_country_profile`, with 27 figures. `fct_country_figure` has the same by row, with its year, the value five years before, the rank and the percentile. `dim_figure` says what a figure is,
  where it comes from, its years, how many countries have it and the value of the country in the middle.
- **`gld_countries.dim_country` is the dimension**, not a copy of it. Groups of countries, such as the euro area, are left out.
- **The newest value of each country**, at most five years older than the newest of any country. Surveys such as the one behind the Gini index are not made each year, so one year for all would leave most countries out. The
  year stands next to each value.
- **Similar countries** are those with the nearest percentiles in the figures that both have. How large a country is does not count.
- **Empty is not zero**: a country that is not in a source stays empty.

## Checked
On 2026-12-27, on the real Gold tables: 217 countries and 27 figures in about a second. Sweden is most like Denmark, Portugal like Lithuania and Spain, the United States like the United Kingdom and Canada, Singapore like the
United Arab Emirates. The tests use these tables, with only the columns that are needed.

## What it cannot say
- **Taiwan** and a few territories are not in the World Bank's list, so they have no profile, though other pipelines have figures for them.
- Debts, house prices and Treasuries are known for 42 to 59 countries only. The number of countries stands next to each rank.
- The score of the dashboard is the mean percentile of the figures where most people would agree what is better. It is a way to sort, not a judgement of a country.

## Consequences
- A new figure is a title, a unit and a query in `country_figures.py`.
- **Rollback:** go back to the version before. The schema `gld_country_profiles` can be deleted. Nothing else reads it.
