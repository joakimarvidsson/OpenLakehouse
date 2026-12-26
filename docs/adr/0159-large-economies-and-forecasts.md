# 0159. Large economies by month and their forecasts, from the OECD

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0013 (pipeline plugins), ADR-0125 (countries of the World Bank)

## Context
The World Bank's figures (ADR-0125) are by year and come a year late. Eurostat (ADR-0132) is by month, but only for Europe. "How high is inflation in Japan now?" and "what is expected for next
year?" had no answer. The OECD publishes both for the large economies, in one format, without a key, for any use with credit.

## Decision
- A new plugin `domains/economies` asks for five tables, one request each: key indicators by month and by quarter, consumer prices, and the newest Economic Outlook. The service answers with the
  newest version of a table when the version is left out, so a new Outlook arrives by itself. `edition` says which one it is.
- **Location dimension.** `dim_economy` has 51 countries and six groups (euro area, EU, G7, G20, OECD, world), with `kind` to tell them apart. Countries join `gld_countries.dim_country`.
- **Prices come from two tables.** In 2026 most countries moved to a new classification of what people buy, and the OECD put them in a new table. The older one goes on for the others, such as the USA
  and Germany, and stops for the rest. The newer table wins where it has a number. The inflation among the key indicators is the older table only: Japan's ends in 2021 there.
- **`fct_newest`.** Countries publish at different speeds, so no single month has them all. This table has the newest number of each indicator and country, with the month it is about. Numbers older than
  a year are left out.
- **`is_forecast`.** The OECD does not mark which years are forecasts. A year counts as one until the end of the April after it, because most countries have counted it by then.
- The run stops when an indicator or most countries are missing, and Gold stays as it was.

## Alternatives
- The International Monetary Fund's World Economic Outlook has more countries, but its terms restrict commercial use of some data. Left out.
- One long table of series: easy to load, but people and assistants look for a column named `unemployment_pct`.

## Consequences
- Confidence surveys ask different questions in each country, so the column says to compare a country with its own past only.
- A number can be missing for a real reason: the USA did not count prices in October 2025, so there is no yearly inflation for October 2026.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_economies`, `slv_economies` and `gld_economies`. Nothing else reads them.
