# 0244. Who owns the wealth of the USA

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0232 (how Americans live)

## Context
The platform has incomes, rents and house prices of the USA, but could not say who owns what. "How much do the top 1% own", "how rich are millennials" and "who owns the stocks" are among the first questions about money. The Federal Reserve answers them each quarter in its Distributional Financial Accounts. They are in the public domain and need no key.

## Decision
- `domains/wealth` reads one archive with six files: households by wealth, income, age, generation, education and race.
- **The top 1% and the top 10% are groups here.** The source has the top 0.1% and the next 0.9% apart, so a query for the top 1% would find half of it. `is_combined` marks the groups that overlap.
- **Names that people use**: Homes, not "Real estate"; Private businesses, not "Miscellaneous other equity". `dim_item` has the name of the source beside it. The items do not overlap, so they add up to all assets and debts.
- **`fct_group` has one row for each group now**, with its share in 1989 and the wealth that one needs to belong to it. The source tells this limit only for the quarters of its survey, every three years, so the quarter stands beside it.
- Silver stops the run if the six groupings do not have the same wealth together, if what a group owns does not add up, or if a group is new or missing.
- The archive is small and the Board corrects the past, so all of it is read when it changes.

## Checked
On 2026-12-28: 119,200 figures, 149 quarters, 2 seconds. In September 2026 US households had 186 trillion dollars. The top 1% own 29.0% (22.8% in 1989), the bottom half 2.5%. The shares are those that the Board publishes in its own files of shares, to the last digit. The top 1% begin at 13.9 million dollars in the survey of 2025.

## What it cannot say
- Amounts are dollars of the time, without inflation taken out. Shares can be compared over the years.
- Wealth per household is a mean, and a few rich households move it. The median is in the survey and not here.
- Between surveys the Board estimates how wealth is spread. The newest quarters change when a new survey is there.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_wealth`, `slv_wealth` and `gld_wealth` can be deleted. Nothing else reads them.

## Alternatives considered
- The World Inequality Database has many countries, with other definitions and other terms. Not looked at yet.
- The Survey of Consumer Finances itself: has medians, but only every three years, and needs weights and five copies of each household.
