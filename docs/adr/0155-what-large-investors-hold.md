# 0155. What large investors hold, from their reports to the SEC

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0117 (company filings, and the contact that the SEC wants), ADR-0154 (the SEC's files)

## Context
Whoever manages more than 100 million dollars of US shares tells the SEC after each quarter what they hold (Form 13F). The SEC publishes these reports as tables, about three million
holdings each quarter. They answer who owns a company, and what a known investor buys. As filed, they are full of traps: amendments, reports in the wrong unit, and wrong numbers.

## Decision
- A third pipeline in `domains/filings`, `holders_medallion`. It reads the SEC's page for the addresses of the files, because their folder changes, and follows links to that host only: the
  contact goes nowhere else. Files are read in parts, so that memory does not grow with them.
- **Which report counts:** the newest whole one of each investor and quarter, and what later amendments add to it. Late reports about a quarter wait until the file of that quarter is loaded.
- **Units:** dollars since 3 January 2023, thousands of dollars before. Some still write thousands. Value divided by shares gives a price, and at least five investors with the same share
  give the usual one. A report that is a thousand times off as a whole is corrected and marked. A single row that is ten times off is set aside.
- **Bought and sold** compares with the quarter before, where the investor reported it. When a tenth of the investors has exactly the same multiple of their shares, that is a share split
  and no purchase.
- Options count with the value of their shares, so they are kept apart from what an investor owns.
- Gold: `dim_manager` is a location dimension (city, state or province, region, country) and joins to `gld_countries.dim_country`; `dim_security`; `fct_holding`, `fct_manager_quarter` and
  `fct_security_quarter`. Each quarter is a partition, and only quarters with something new are calculated again.
- Who signed a report, with a telephone number, is in the files but is never loaded.

## Consequences
- Reports show US shares only, 45 days late, and neither short positions nor cash. Two investors can report the same shares.
- Securities have the number that is in the reports (CUSIP), which belongs to CUSIP Global Services. An installation loads it from the SEC for itself. This repository has none: tests use
  other numbers.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_holders`, `slv_holders` and `gld_holders`. Nothing else reads them.
