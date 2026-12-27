# 0216. The most is not the highest change

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0151, ADR-0199 (the assistant's query is compared with the question and the tables)

## Context
Asked where the most new homes were allowed, the local model ordered the counties by `homes_change_pct`. First came Pennington in Minnesota, which went from 1 home to 133. The result looked right, because the column is about homes and the numbers were high.

## Decision
- When a question asks for the most, the biggest or the top, and the query puts the highest change in percent first, the assistant is told so. The note names the figure itself when the table has it, such as `homes`, and gives the whole query with that order, because the model sent the same query four times.
- Only the part of the question that asks for the most counts: "who built the most, and how did that change?" asks for the most. Nothing is said when that part is about a change in any words, such as grew, increase, fastest or percent, or when it is about what fell.

## Consequences
- None of the 505 queries of the dashboards gets the note with its own title or description.
- The model can keep its query, as with all these notes.
