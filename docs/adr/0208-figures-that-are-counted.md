# 0208. Figures that are counted and not added up

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0151, ADR-0199 (the assistant's query is compared with the question and the tables)

## Context
Asked which makers had the most security flaws used in attacks this year, the local model wrote `COUNT(f.exploited)` on a table that has the number of such flaws in one row for each maker and year. Every maker got 1. The model said that the
data was not complete. The right answer was Microsoft with 33.

## Decision
- When a query with groups counts a whole-number column that is no key, period or rank, the assistant is told to add it up, and gets the whole query with `SUM`.
- That is said in two cases only: every row of the result has the count 1, or the name of the column is a plural, such as `deaths` or `flaws`. `COUNT(*)`, `COUNT(DISTINCT ...)` and counts of measured values stay as they are.

## Consequences
- One more evaluation case, `attacked_makers`, with the real figures of 2025. There are 67.
- A table that really has one row for each thing and a plural column would get a wrong hint. The note names the reason, and the model can keep its query.
