# 0201. The assistant gets the whole corrected query

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0151, ADR-0199 (the assistant's query is compared with the question)

## Context
With the notes of ADR-0199 the local model named the right three states for private money, but not for the last 12 months as asked. The note said which condition to add. The model sent the same query three times more, and then
told the user that the tables cannot be filtered by date.

## Decision
- When every note about a query says exactly what to change, the note ends with the whole query with all changes made.
- Changes are a condition to add (a period, the kind of rows) or a list of names to take out. They are made on the parsed query, not on its text.
- Only for queries of one table. With joins or queries within the query it is not certain where a condition belongs, so there the notes stay as they were. The same when a list is one side of an OR.
- The platform does not run the corrected query by itself. The model decides, and the steps show what ran.

## Checked
The evaluation case `private_money` has the real monthly figures of six states. The first query of the local model gives New York, with 229 billion dollars. The corrected query in the note gives California with 65.2, New York with
21.8 and Texas with 16.1, as the full tables do.

## What it cannot do
- A model can still ignore the note.
- Whether a query should put the lowest first (ADR-0151) is only said in words, and then no whole query is given.

## Consequences
- **Rollback:** revert the change. Nothing is stored.
