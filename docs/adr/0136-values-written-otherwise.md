# 0136. Values that a table writes otherwise

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0083 (hints for queries), ADR-0134 (joins)

## Context
Two evaluation cases ask for the wheat harvest per inhabitant. The local model filtered on `product = 'wheat'`, the table has `Wheat`, and the answer was that there is no such
data. The hint for a query without rows named other tables with a column `product`, which led away from the right one.

## Decision
- When a query of the assistant finds nothing, the platform looks up the texts that it filters on, for three filters at most: which values of that column contain the text, with
  upper and lower case alike. If the column has some, and none is what the query asked for, the assistant gets them: `product has 'Wheat', and not 'wheat'`.
- The lookup is one small query for each filter, and runs as the user. So it shows nothing that the user could not see, and it is in the query history.
- The same is said when a proposed query returns no rows.
- A query that fails because a number is too large for the `DECIMAL` that it casts to comes back corrected, with `DOUBLE`. That was the next mistake of the same question.
- The assistant may take 16 steps instead of 12: a question over two sources needs about ten without a mistake.

## Alternatives
- List the values of every column in the prompt: long, and out of date.
- Tell the model to compare in lower case: small models forget it, and it makes every query slower.

## Consequences
- Other spellings, such as `corn` for `maize`, are not found.
- **Rollback:** revert the change. Nothing is stored.
