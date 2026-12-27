# 0205. The last year is counted from the end of the data

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0151, ADR-0199, ADR-0201 (the assistant's query is compared with the question)

## Context
Asked which states raised the most private money in the last year, the local model counted from today: `month_end >= '2025-12-27'`. The SEC publishes these figures by quarter, and they ended on 30 September. So the "last year" had
nine months, every sum was about a tenth too low, and the answer said nothing about it. Most public data ends weeks or months ago.

## Decision
- When a question names a period ("the last year", "the past two quarters") and the query takes the days after a fixed time or after today minus a period, the assistant asks the table for its last day.
- If less than 92% of the period lies in the data, the note says when the data ends and how many days the query has, gives the whole query counted from the end of the data, and asks to say in the answer when the data ends. Eleven
  of twelve months are too few. A source that is a few weeks behind is fine for a year, but not for a month.
- It costs one more small query, and only when question and query are both about a period.

## Checked
The evaluation case `private_money` with the condition that the model wrote: the corrected query gives the same as the right one. A query for the whole of last year, or on data up to a few days ago, gets no note.

## What it cannot do
- Tables with a year or quarter as a number and no date are not checked.
- "This year" and "since January" are taken as they are said.

## Consequences
- **Rollback:** revert the change. Nothing is stored.
