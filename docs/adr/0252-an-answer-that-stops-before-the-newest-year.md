# 0252. An answer that stops before the newest year

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0245 (rows that do not answer the question)

## Context
"Do fewer Canadians drive into the USA than before?" The small model on this computer found the right table and sorted the years from the newest. Its result began with 2026, 2025 and 2024. Its answer began with 2023, "the recent years". The fall of 2025, which the question is about, was missing.

## Decision
- `asked.stops_early` compares the years in the answer with the years in the result of the last query. If the answer tells of two years or more, and a year that is over and newer than all of them is in the result, the assistant hears the newest rows that it left out.
- Only once in an answer, and only when the question is about now or about more or less than before, names no year itself, and the rows are not a ranking, which can end in any year.
- A second answer is shown whatever it says. A year that is not over can be left out for a good reason.

- The model often starts its second answer with "You're right, I made an error". The user never saw the first one, so this is cut off, for each reason to send an answer back (added in 1.86.0).

## Consequences
- One more step of the model, only for such answers.
- **Rollback:** go back to the version before. Nothing is stored.

## Alternatives considered
- A line in the instructions, "always start with the newest year": the small model has many such lines, and it had sorted by the newest year itself.
