# 0234. A count keeps no filter of a metric, and a key gets the name beside it

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0226 (an amount of money does not say how many), ADR-0191 (codes get the names of their dimension)

## Context
Two answers of the small model in the evaluation of 1.71.0 were wrong. Asked how many orders there were, it asked for net revenue, was told that an amount in EUR does not say how many, and counted the orders itself, but only those above 5 EUR: that is what net revenue leaves out. It said 2 of 3. Asked which makers had the most flaws used in attacks, it answered "microsoft", which is the key, though the table has the name "Microsoft" in the next column.

## Decision
- After a metric that does not say how many, a query on its table that repeats a condition of its filter is sent back once with the whole query without it, unless the question has the value of the condition ("above 5", "paid").
- A key in the result whose own table has a `_name` column for it (`maker` and `maker_name`) gets its names under the rows, as codes with a dimension do. A key with more than one name gets none.

## Consequences
- One more small query for a result that shows a key without its name.
- Where a team counts only some rows on purpose, as a rule of its own, a metric for the count says so better than the filter of an amount.

## Alternatives considered
- Accept small letters in the check of the evaluation: the reader would still see a key.
- Show the filter of the metric less clearly: it explains the amount.
