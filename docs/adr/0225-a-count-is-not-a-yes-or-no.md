# 0225. A count is not a yes or no

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0208 (figures that are counted)

## Context
Asked which makers had the most flaws that are used in attacks, the small local model wrote `exploited = 1`. That column holds how many flaws were used in attacks. The query found no rows, and the answer was that there is no such data. On a larger table the same query finds the makers with exactly one such flaw, which is wrong and looks right.

## Decision
When a query compares a whole number that is an amount with 1 or TRUE, and the highest value in the table is above 1, the model is told that the column is a count, up to what number it goes, and how to add it up or find the rows with any. The result is not to be used. Keys, years, ranks and places are left alone, as are columns with only 0 and 1, and questions that say one, exactly, only or first.

## Consequences
One small query for the highest value, only for queries with such a condition.

## Alternatives considered
Renaming the columns to `exploited_flaws` and the like: a breaking change for dashboards and queries of users, and it helps only in our own tables.
