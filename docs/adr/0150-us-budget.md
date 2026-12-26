# 0150. The budget of the US government

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0127 (the national debt)

## Context
The platform had what the US government owes, pays as interest and sells at auctions, but not why the debt grows: what comes in as taxes and customs duties, and what goes out. The
US Treasury publishes both each month, and the money in its account each working day, on the service that the debt pipeline asks already. No key is needed.

## Decision
- **A pipeline of its own, `budget_medallion`,** in the plugin `domains/debt`. It shares the address (`OLH_DEBT_URL`) and the download with the debt pipeline, and can be run alone.
- **Two tables:** receipts and spending by line of the budget since March 2015 (table 9 of the Monthly Treasury Statement), and the closing balance of the main account since October 2005
  (Daily Treasury Statement).
- **`gld_budget.dim_budget_line`** has every tax and field of spending with a group and one sentence on what it is, in our own words. A line that we do not know yet gets into it by itself.
- **`gld_budget.fct_budget_month`** has the amounts by line, **`fct_budget_total_month`** receipts, spending, the deficit and the share of the receipts that goes into interest, and
  **`fct_cash_day`** the cash.
- **Twelve months are calculated from the sums since October,** not by adding single months. The Treasury corrects earlier months only in these sums, so adding months gives a slightly
  wrong year. In September the value is the financial year, as the Treasury names it: a deficit of 3132 billion dollars in 2020.
- **Each month has to add up:** the lines have to be the total that the Treasury prints, to 1000 dollars, or Gold stays as it was.

## Alternatives
- The tables by ministry and program (tables 4 and 5): thousands of lines with changing names. A possible next step.
- The daily deposits and withdrawals: mostly debt that is sold and paid back, which would look like income and spending.
- More tables in the debt pipeline: its run would get longer, and questions on taxes would find a pipeline on debt.

## Consequences
- The budget of a month comes out in the middle of the next one. The cash is one or two working days old.
- Net interest here is lower than in `gld_debt.fct_interest_month`, which has all interest, also what the government pays to its own funds. The dimension says so.
- **Rollback:** go back to the earlier version. It ignores the new tables, which stay and can be deleted.
