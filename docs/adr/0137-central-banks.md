# 0137. Policy rates and inflation from the Bank for International Settlements

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0013 (pipeline plugins), ADR-0125 (countries as a location dimension), ADR-0134 (joins)

## Context
There were market rates of the United States and the euro area (ADR-0123, ADR-0126), and yearly figures of all countries. Nothing said what a central bank decided, and
when, and only Europe had inflation by month (ADR-0132).

## Decision
- A new plugin, `domains/centralbanks`, loads two files of the BIS in bulk, without a key: the policy rates of 49 central banks, by day since 1945 at the earliest, and
  consumer prices of 63 countries, by month. The first unpacks to about 480 MB, so it is read in parts and only the columns that are needed are kept.
- **Gold** has a location dimension, `dim_country`, with the key of the countries of the world, the central bank, what its rate is, and since when a country has the euro;
  `fct_rate_change`, one row for each raise and cut; and `fct_country_month` with the rate, inflation and the difference of both.
- **Countries with the euro get the rate of the euro area** from the month they joined, and `is_euro_rate` says so. When they joined is a list in the plugin, because the BIS
  only ends their own rates.
- **Two checks use the BIS's own figures.** Its rate of each month has to be the rate of the last day, and its inflation what its index changed by. If more than 0.5% and 1%
  differ, the run stops and Gold stays as it was. On 2026-12-26 it was 12 of 25,156 and 274 of 47,615, most of them in Chile before 1955.
- Days without a value, such as Sundays, are delivered as missing. They are kept in Bronze, and they are no change of a rate.

## Licence
The [terms of the BIS](https://data.bis.org/help/legal) let everybody use its statistics when it is named, when nothing suggests that it endorses the result, and when a paid
product does not cost more because of them. The table comments and the dashboard name it. Rows of twelve countries since 2015 are in the repository for tests.

## Alternatives
- FRED: its terms forbid storing many of its series.
- The IMF: its terms restrict commercial use.
- The interface of the BIS for single series: it was not available on the day of this decision, and the files hold everything in one download.

## Consequences
- In early years many rates are market rates, which move every day, so `fct_rate_change` has thousands of rows for some countries before 1995. `rate_description` says what the
  rate was when.
- A country that takes the euro needs a new row in the list, and until then it keeps its last own rate.
- **Rollback:** go back to the version before. The schemas `brz_central_banks`, `slv_central_banks` and `gld_central_banks` can be deleted.
