# 0259. Stress in financial markets

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0116 (open market data), the `funding` domain (hedge funds, repo and money funds from the same office)

## Context
The lakehouse has prices, rates, funds and banks, and no single answer to "how stressed are the markets today, and how does that compare with 2008 or 2020?". The US Office of Financial Research (OFR) publishes one: its Financial Stress Index, built each trading day from 33 market variables such as yield spreads, valuation measures and interest rates. Zero is the average of the whole history, above zero is more stress than usual. The OFR splits each day's value in two ways that both add up to it: five causes (credit, equity valuation, safe assets, funding, volatility) and three regions.

## Decision
1. **A pipeline of its own in the `funding` package**, `market_stress_medallion`. It has another source file and another rhythm (each trading day) than the monthly and quarterly series of `funding_medallion`, and a failure of one must not stop the other.
2. **The source is one CSV file** without key or account, <https://www.financialresearch.gov/financial-stress-index/data/fsi.csv> (setting `market_stress_url`). Works of the OFR are works of the US government without copyright; it asks for credit, which every table comment gives ("Source: US Office of Financial Research, OFR Financial Stress Index"). The file is in the test fixtures unchanged.
3. **Every run replaces the whole history.** The OFR corrects old days, and the weights behind the index change with the data, so there is nothing to append to. A file with fewer than 99% of the days that are here is refused.
4. **The run checks that the parts add up.** The five causes must equal the index within 0.01 on every day. The three regions must too, except on at most five days: the file has one such day (1 November 2018, 0.108 short). A new or missing column, or parts that stop adding up, stop the run before anything is replaced: the tables say "the causes add up to stress".
5. **Gold says how rare a day is.** `stress_rank`, `calmer_than_pct` (the part of all days since 2000 with more stress), `change_1m` and `change_1y` against the last trading day at least a month or a year before, and `main_cause`, which is empty when no cause is above normal. Small models cannot work these out reliably themselves.
6. **Names in plain words**: `shares` for "Equity valuation", `main_cause` values such as "Money for banks" and "Swinging prices".

## Consequences
- The newest day is about two trading days old.
- The numbers of old days can change a little between runs, and with them ranks and shares.
- It is a measure of stress in markets, not a forecast and not investment advice; the OFR says so itself.
- **Rollback:** remove the pipeline and drop `brz_funding.stress_raw`, `gld_funding.fct_market_stress_day` and `fct_market_stress_year`. Nothing else reads them.

## Alternatives considered
- The stress indexes of the Federal Reserve Banks of St. Louis and Kansas City: weekly or monthly, United States only, without causes.
- More series in `funding_medallion`: the API of the OFR for short-term funding does not have this index.
