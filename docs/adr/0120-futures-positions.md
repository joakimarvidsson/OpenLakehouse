# 0120. Who holds US futures, from the CFTC

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for more real sources, like the public financial datasets. The US Commodity Futures Trading Commission (CFTC) publishes the
[Commitments of Traders](https://publicreporting.cftc.gov/stories/s/r4w3-av2u): for each futures market with 20 or more large traders, how many contracts each
kind of trader holds. It covers corn, gold and oil as well as currencies, interest rates and share indexes, and needs no key.

## Decision
- **The legacy report, futures only.** It has the same three kinds of traders for every market, back to 1986. Three years are loaded by default, about 53,000 rows
  in a few seconds.
- **Gold is a star schema.** `gld_positions.fct_market_report` has the positions, the net positions, the change since the report before, and `range_3y`: where
  the net position of noncommercial traders stands between its lowest and highest of three years. `gld_positions.dim_market` has name, exchange, commodity and group.
- **The CFTC's words are kept** (commercial, noncommercial), and the comments explain them.
- **A row must add up.** Everything bought, and everything sold, equals the open contracts. A row that is off by more than 5 contracts is set aside. Markets that
  the CFTC adds up from several contract sizes are rounded, so they can be off by one or two. `is_consolidated` marks them, because they count contracts of
  other markets again.
- **A report is not always a week after the last one.** So the fact table is by report, and a change is empty when the report before is more than 14 days older.
- **Real rows as test data.** 416 rows of four markets are in the repository: work of the US government is free of copyright in the United States.

## Alternatives
- The disaggregated report and the one on financial futures: more kinds of traders, but each covers a part of the markets only, from 2006.
- Yearly archives from cftc.gov: large files to unpack, and the web site turned our program away.

## Consequences
- The pipeline needs access to `publicreporting.cftc.gov`. `OLH_CFTC_URL` names a mirror.
- The positions of a Tuesday come out on Friday, mostly. Use the date of the publication, not `report_date`, to test a trading idea on the past.
- This is information, not advice.
- **Rollback:** delete the schemas `brz_positions`, `slv_positions` and `gld_positions`. Nothing else reads them.
