# 0130. Quarterly figures of US companies

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0117 (yearly figures of companies from the SEC)

## Context
Yearly figures show a change up to a year late. The SEC has the quarters in the same service, but not all of them: a company files three quarterly reports and a yearly one,
and the yearly one rarely has the last three months by themselves. In 2024 and 2025 about 5,400 companies report their profit for each of the first three calendar quarters,
and about 1,200 for the fourth.

## Decision
- **The same pipeline loads the quarters**, with the same rules. `quarters: false` leaves them out. Three years are 112 more requests, about a minute. They start with
  the half year before, because many financial years do.
- **The missing quarter is calculated**: the year without its other three quarters. Only when all three are there, follow each other, and fill the rest of the year. A quarter
  that a company reports always wins. `is_calculated` marks each row that has such a figure.
- **We checked this on the companies that report the quarter as well.** For 1,174 figures the calculation could be compared: 87% differ by less than 1%, and 12% by more than
  5%. One cause is a company that corrects an earlier quarter in its yearly report: then the SEC's quarters and its year do not fit together. So the mark matters.
- **Earnings per share are not calculated**, because the number of shares changes, and a revenue below zero is left out.
- **Cash flows are left out**: quarterly reports have them from the start of the year on, not for three months.
- **A quarter belongs to the calendar quarter that it is mostly in**, as the SEC does it, so that companies with other financial years can be compared.
  `quarter_started_on` and `quarter_ended_on` have the days.
- **The quarters have their own tables in Bronze and Silver.** An earlier version of the platform reads every period without a day as a year, so quarters in the old tables
  would have broken it. Now it works on the same data.

## Alternatives
- Leave the last quarter empty: honest, but then no company has a full year of quarters, and growth from the third quarter on is missing.
- Read each filing by itself: thousands of requests, and the numbers are the same.

## Consequences
- The half year before the first year is there, too, without calculated quarters.
- **Rollback:** go back to the earlier version. Delete `brz_filings.quarter_figures_raw`, `slv_filings.company_quarter_figures` and `gld_filings.fct_company_quarter` if you
  do not want to keep them.
