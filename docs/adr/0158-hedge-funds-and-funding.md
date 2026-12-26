# 0158. Hedge funds, repo and money market funds, from the Office of Financial Research

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0013 (pipeline plugins), ADR-0120 (positions of the CFTC)

## Context
We know what hedge funds hold in futures (ADR-0120), but not how large they are, how much they borrow and where. The US Office of Financial Research (OFR), an office of the Treasury, sums up
the confidential reports that funds file with the SEC, collects every trade of the repo market, and counts what money market funds hold. It publishes these series without a key, and its work
has no copyright.

## Decision
- A new plugin `domains/funding` loads three of its datasets whole, in three requests: hedge funds by quarter since 2013, repo by day since 2014 and money market funds by month since 2010.
- The names of the series are codes, such as `FPF-STRATEGY_RV_GAV_SUM`. Gold has columns and plain words instead: strategies, asset classes, lenders, investors and scenarios.
- **Final before preliminary.** Repo numbers are final after about a quarter. Gold takes the final one where there is one, and `is_final` says which it is.
- **One name for each term.** In August 2025 the OFR split "up to 30 days" into two series. Gold has "2 to 30 days" throughout, with the rate weighted by volume.
- **Tri-party without the Federal Reserve**, whose own operations would hide what the market does.
- Leverage is gross assets for each dollar of the investors, calculated the same way for each strategy and for all. It is what the OFR publishes for each strategy.
- The strategies, asset classes, investors, money market assets and collateral have to add up to the OFR's own totals, within 1%. Otherwise the run stops and Gold stays as it was.
- Bronze keeps the newest delivery, because each one has every day since the start. Earlier ones are in the history of the table.

## Alternatives
- The New York Fed's own reference rates, which the OFR copies: the New York Fed has its own terms, and a person has to accept those. Left out.
- The OFR's Financial Stress Index: it is made from prices of commercial providers, so it is not clear that the numbers are free. Left out.
- One long table of series: easy to load, but nobody finds "leverage of macro funds" in it, and an assistant even less.

## Consequences
- Only sums over many funds. No single fund can be found, and the OFR leaves a number empty where one fund would show. These stay empty.
- Quarters come about ten weeks late. The schedule asks each working day, because repo numbers are daily.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_funding`, `slv_funding` and `gld_funding`. Nothing else reads them.
