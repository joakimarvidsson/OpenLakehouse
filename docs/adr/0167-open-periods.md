# 0167. The assistant notices figures of a period that is not published in whole

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0151 and ADR-0157 (does the query answer the question), ADR-0166 (grants)

## Context
The grants of 2026 are a quarter of those of 2025, because the Department of Health has published nearly nothing yet. "Did grants go up or down in the latest year?" then has an answer that is wrong and
looks right. The tables say it in the column `is_complete`, but a model that writes `GROUP BY fiscal_year` does not look at it.

## Decision
- After a query of the assistant, the tables that have a column `is_complete` are asked which periods are not. If one of them is in the result, in a condition of the query, or picked as the newest
  one, the model gets a note: leave it out with `WHERE is_complete`, or say that it is not complete.
- It is a note, not an error, because "how much so far?" is a fair question.
- A query that already uses `is_complete` gets no note, and tables without the column are not asked, so other questions cost nothing more.
- The evaluation case `open_year` has the real figures of the five largest agencies.

## Alternatives
- Leaving out such periods in Gold: then nobody sees the newest figures, which are right for the agencies that did publish.
- A line in the description of the table: it is there already, and small models pass over it.

## Consequences
- One small query more for those tables. New sources that publish late get the same help when they have `is_complete`.
- A total over all years is not pointed out, because the result does not say which years it has.
- **Rollback:** go back to the version before. Nothing is stored.
