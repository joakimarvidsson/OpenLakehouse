# 0131. What the interest on the US national debt costs

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0127 (the US national debt)

## Context
The debt by kind of security has an estimate of its interest: the amount times the average rate. People ask what the government really pays. The US Treasury publishes it
for each month since May 2010, by kind of expense.

## Decision
- **The same pipeline loads it** into `gld_debt.fct_interest_month`: the interest of the month, how much of it goes to others than the government itself, the sum since the
  financial year began in October, and the last twelve months with their change.
- **It has no link to `dim_security`.** The Treasury counts interest by kind of expense, with discounts and premiums of their own, and names the securities differently.
  `slv_debt.interest` has every line.
- **The Treasury's own sum since October checks ours.** Each month has to be what that sum grew by, or the run stops and Gold stays as it was. In 16 years, no month is off.
- **Twelve months are empty until there are twelve**, so that no sum looks like a year and is not.
- **An installation that already has the debt loads all of the interest on its next run**, and only the last two years of the rest.

## Alternatives
- Replace the estimate: it is there by security and since 2001, so both stay. The estimate is of the rates now, the new figure is what the past months cost.
- Interest payments in the Daily Treasury Statement: when cash leaves the account, which jumps with the dates of the coupons.

## Consequences
- The interest includes what the government pays to its own funds, such as Social Security. `public_usd` is without it. News reports often name a third figure, the net
  interest of the budget, which also subtracts interest that the government receives.
- **Rollback:** go back to the earlier version, which ignores the new rows. Delete `slv_debt.interest` and `gld_debt.fct_interest_month` if you do not want to keep them.
