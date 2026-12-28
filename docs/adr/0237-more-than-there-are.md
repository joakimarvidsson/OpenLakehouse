# 0237. A question for more than the rows can give

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0151 (does the query answer the question)

## Context
"Which three bachelor's degrees pay the most four years after graduation?" failed once in the evaluation of 1.71.0. The small model grouped by `degree`, which is bachelor or master, got two rows, and said that the data has no other bachelor's degrees. The table has a row for each program.

## Decision
When a question asks for a number of things, the result has fewer rows, and the question names exactly one value of the column that the query groups by, the result comes with "do not answer from this result yet": keep only this value, and make a row for each value of another column. With one other text column the whole query is given.

## Consequences
- Fewer rows alone are no reason: there may be only two. The value in the question is what tells.
- One evaluation case fails less by chance. It passed in earlier runs.

## Alternatives considered
- Name the column `level`: clearer here, but a change to a table of a 1.x release, and the next table has the same trap.
