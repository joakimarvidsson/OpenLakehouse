# 0198. A profile of every US listed company across pipelines

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0117 (company filings), ADR-0154 (trading activity), ADR-0188 (county profiles), ADR-0195 (trades of insiders)

## Context
Three pipelines know something about the same US listed companies: what they report, how their shares trade, and what their directors and officers buy and sell. "Which large companies grow and are profitable, while their
insiders buy" or "which companies are like NVIDIA" needs all of them, with ratios that are easy to get wrong: a margin of a company with nearly no sales, a figure that a bank does not report, a report of bad news that was
only loaded for some companies. ADR-0188 solved the same for counties.

## Decision
- A pipeline `company_profiles` in `domains/filings`. It loads nothing itself and builds `gld_companies` from the Gold tables of the others.
- **One row for each company** in `fct_company_profile`. `fct_company_figure` has the same by row, with the year, the value of the year before, the rank among all and the rank in its industry. `dim_figure` says what a figure
  is, where it comes from, its year and the company in the middle.
- **`gld_filings.dim_company` is the dimension**, not a copy of it. The tables have the name of the company too, so that a small model does not have to find the join.
- **Only the number at the SEC joins the pipelines** (CIK). What large investors hold has no such number, only names that are shortened in many ways, so it is not in the profile. A wrong match would be worse than none.
- **Shares only of a million dollars or more**, of revenue, equity or assets, and growth only if the year before has that. A profit, loss or expense of 1,000 billion dollars is a report in the wrong unit and is left out, and so
  is equity above all that the company owns.
- **Empty is not zero**: what a company does not report stays empty, such as the cash flow of a bank. Bad news is zero only for a company whose filings of the whole last year were loaded.
- **Similar companies** are those with the nearest percentiles in all figures that both have, at least 6 and three
  quarters of its own: else a company that reports little seems to be like everybody. That is about their figures, not about what they sell, so the industry of the similar one stands next to it.
- The comparison is one function for counties and companies (`openlakehouse.pipelines.profiles`).
- **Profit and equity with other owners** (`ProfitLoss`, and equity including noncontrolling interests) are used in `filings_medallion` where a company reports only these. The first run on all companies missed the profit of Ford and the equity of UnitedHealth.

## Checked
On 2026-12-27, on the SEC's own files without trading: about 6,100 companies with 12 figures. The first run had a loss of 3,500 billion dollars, equity of five times the assets, and companies with six figures as neighbours of the
largest. After the corrections the companies most like Microsoft are Alphabet, Netflix and Intuit, and those most like Costco are Walmart, Dollar General and BJ's Wholesale Club. The company in the middle keeps 1.8% of its sales as profit.

## What it cannot say
- Whether a share is cheap: there is no price in it. The SEC has none, and prices have licences.
- Which year ends when: the year is the calendar year that the financial year is mostly in.
- It is not advice to buy or sell.

## Consequences
- A new figure is a title, a unit and a query in `profile_figures.py`.
- **Rollback:** go back to the version before. The schema `gld_companies` can be deleted. Nothing else reads it.
