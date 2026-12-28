# 0251. What the US government takes in and spends each day

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0150 (the budget of the US government), ADR-0127 (its debt)

## Context
The budget (ADR-0150) comes once a month, two weeks after the month. The Daily Treasury Statement says on the next working day what came in and what went out, in 700 lines from customs duties to NASA, since October 2005. ADR-0150 left these lines out, because new debt stands among the income and debt paid back among the spending: on a usual day, that is many times the taxes.

## Decision
- `government_cash_medallion` in `domains/debt` loads all lines. It uses the setting and the service that are already there.
- **`is_financing`** marks new debt, debt paid back and moves between accounts. The tables by day have only the rest, and their columns are named income and spending.
- **Themes.** The Treasury renames its lines every few years. "Social Security Benefits (EFT)" is "SSA - Benefits Payments" since July 2021. Each line gets a theme from words in its name (`flows_names.py`), and the theme stays the same over all years.
- **The lines must add up.** The statement has totals since April 2022. A day whose lines are not its total stops the load before Silver changes.
- **The same days.** A month or a financial year that is not over is compared with the same days of the year before, never with the whole of it.
- **Tariffs paid back have their own theme**, "Customs refunds and border agency". The agency paid out 1 to 3 billion dollars a month until April 2026, and 143 billion from May to September: [refunds of the tariffs](https://www.cbsnews.com/news/trump-ieepa-tariff-refunds-businesses/) that the Supreme Court ended in February. Among "Homeland security" nobody would find them. The money of the agency for its own work is in the same line of the statement, so the theme is not refunds alone.
- After the first load, only the year of the newest day is asked for. The Treasury corrects days a little later.

## Checked
On 2026-12-28: 495,069 lines from 2005-10-03 to 2026-12-23. They add up on all 1,174 days with totals. In the financial year 2026: 5.2 trillion dollars of taxes on income and wages, 333 billion of customs duties, 1.47 trillion for Social Security and 709 billion of interest. In the theme "Other" are 8% of the income and 5.5% of the spending.

## What it cannot say
- This is money that moved on the day. The budget books some amounts on another day, so months differ from `gld_budget`. For the official deficit, use the budget.
- Until February 2023, taxes of companies and excises were in one line with the taxes on wages. So "Excise, estate and other taxes" is too low before, and "Income and payroll taxes" too high.
- A day can be below zero, when the Treasury corrects a line: three days since 2005.
- A single day says little. Social Security is paid on Wednesdays, and salaries at the start of the month.

- Since 1.86.0 the table of the days has `customs_paid_out_usd` beside `customs_usd`. Asked how much was paid back in tariffs, the small model found the day table, took its only column with customs in the name, and answered 1.7 trillion dollars: all tariffs taken in since 2005.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_government_cash`, `slv_government_cash` and `gld_government_cash` can be deleted. Nothing else reads them.

## Alternatives considered
- Only the amounts of the budget by month, as before: six weeks late in the worst case, and nothing about a single agency.
- The other tables of the statement, on debt sold and paid back by kind: `gld_debt` has this by month.
