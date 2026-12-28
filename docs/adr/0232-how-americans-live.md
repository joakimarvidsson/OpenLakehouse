# 0232. How Americans live, from the files of the American Community Survey

- Status: Accepted
- Date: 2026-12-28

## Context
"How much do tenants pay?" and "How many people are out of work here?" had no table to answer them. The US Census Bureau asks 3.5 million homes a year about rent, income, work, schooling and more, and publishes the results in the public domain. Its API needs a key and binds whoever uses it to terms. The same figures lie as plain files on `www2.census.gov`, without a key.

## Decision
- `households_medallion` reads these files. One edition a year is about that year, for areas of 65,000 people or more: `fct_usa_year`, `fct_state_year`, `fct_city_year`, `fct_metro_year`. One is about five years together, for every county: `fct_county_year`.
- Columns are found by what they mean, in the list that comes with each edition, and never by their number. In 2025 two classes of schooling became one, and all columns of the long table after them moved: what was the bachelor's degree is now the class of professional degrees.
- Where the Bureau gives a table in a long and a short form, the edition about one year uses the short one: it covers 1,525 areas instead of 554 for the way to work.
- A file has its areas from large to small. Reading stops after the last kind that is needed, so nine editions load in 90 seconds instead of downloading several gigabytes.
- The people of the states, and of all counties, must be exactly those of the country, and no part may be larger than its whole. Otherwise the run stops and Gold stays.
- These are estimates. Rent, income and home value have their margin of error, and a change against the year before says whether it is larger than the margins. Editions of five years overlap, so their tables have no change.

## Consequences
- Figures start in 2021: older files have another format.
- `unemployed_pct` is not the official monthly rate, and says so in its description.
- Puerto Rico has its own survey and is left out, so states add up to the country.

## Alternatives considered
- The API of the Census Bureau: needs a key and the consent of each user to its terms.
- Fair market rents of the Department of Housing: its site refuses programs, and the figures are limits for subsidies, not what people pay.
