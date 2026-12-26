# 0149. What companies do with their money

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0117 (yearly figures of companies)

## Context
`gld_filings.fct_company_year` had sales, profit and the cash that came in, and not where the cash went: into investments, dividends, or the company's own shares. It also had no cash
and no debt. The SEC has these figures in the same place, for all listed companies.

## Decision
- **Seven more figures for each year:** `capital_expenditure`, `dividends_paid`, `share_buybacks`, `stock_compensation`, `cash`, `long_term_debt`, and `free_cash_flow`, which is the cash
  from the business without the investments.
- **Companies use different names for the same thing.** Investments have two names, dividends three and long-term debt four. The first that a company reports is used, as with sales.
  Where the debt comes in two parts, due within a year and later, they are added.
- **An empty field stays empty.** It can mean that a company paid nothing, or that it has yet another name for it, and the filing does not say which. Zero would be a guess.
- Payments, cash and debts below zero are set aside in `slv_filings.figure_rejects`.
- Only years: companies report cash flows for the year up to the quarter.
- The dashboard **Companies overview** shows it for the twelve companies that earn the most cash.

## Alternatives
- All figures of a company in one file (`companyfacts`): one request of several megabytes for each of 6,000 companies, where a frame has all companies at once.
- Debt with short-term loans: names differ too much between industries for a sum that can be trusted.

## Consequences
- A run asks for about 90 more frames for three years, which takes about a minute more.
- Years that were loaded before have empty fields until they are loaded again: run the pipeline once with as many `years` as you have.
- Banks have no investments and no free cash flow here, because they use other words.
- **Rollback:** go back to the earlier version. It ignores the new columns and leaves them empty for the years that it loads.
