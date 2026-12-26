# 0132. European economies by month, from Eurostat

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0125 (countries of the world), ADR-0126 (interest rates of the euro area)

## Context
The figures of the countries (ADR-0125) are yearly and up to two years old. Prices, jobs and interest are news every month. Eurostat, the statistics office of the European
Union, publishes them for each country in the same way, [without a key](https://ec.europa.eu/eurostat/web/user-guides/data-browser/api-data-access/api-introduction), and
lets anybody [use them for anything](https://ec.europa.eu/eurostat/help/copyright-notice) who names the source.

## Decision
- **Eleven figures from four tables**: consumer prices in all, without energy and food, of energy, of food and of services, and the price index; unemployment in all, under 25
  and in people; the yield of government bonds of about 10 years; and industrial production.
- **A star with a location dimension.** `gld_europe.dim_country` has the 38 countries with data, the European Union and the euro area, with their membership and since when they have the euro.
  `gld_europe.fct_indicator_month` has a row for each figure, country and month, with changes and the rank in the Union. `gld_europe.fct_country_month` has a column for each
  figure, which is easier for people and for the assistant.
- **The same key as the countries of the world**: `country_code` is the ISO code of three letters, and the World Bank's codes for the two groups. So both stars join.
- **Only members of the EU and of EFTA, and candidates.** Eurostat's tables also have the United States, Japan and others, whose data may not be used commercially. The
  pipeline never stores them, and its log names them.
- **The euro area is the one of today.** Eurostat's code has the number of members, such as EA21, and the pipeline takes the newest. For bond yields there is only the one with
  the members of each time.
- **Eurostat checks itself.** Inflation is what the price index changed by in a year. We calculate it again, and the run stops when more than 1% of the months differ. On
  2026-12-26 none of 12,070 did.
- **Every run asks for all months**, 4 MB in about five seconds, because Eurostat corrects seasonal figures far back. A table whose edition is loaded is not stored again.

## Alternatives
- The US Bureau of Labor Statistics for the United States: its interface allows 25 questions a day, and its terms ask every user to answer for damages. That is a decision of
  each installation, so it is not here.
- National statistics offices: closer to the source, but each has its own format.

## Consequences
- The pipeline needs access to `ec.europa.eu`. `OLH_EUROSTAT_URL` names a mirror.
- A country that joins the EU or takes the euro needs a new line in `places.py`. A weekly test notices a new euro area.
- **Rollback:** delete the schemas `brz_europe`, `slv_europe` and `gld_europe`. Nothing else reads them.
