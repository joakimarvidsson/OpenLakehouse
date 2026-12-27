# 0199. Kinds of rows that stay apart, and rankings of a few names

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0151 (the assistant's query is compared with the question), ADR-0157 (figures that must not be added up)

## Context
Asked on the full tables of the SEC in which three states new offerings of companies raised the most private money in the last 12 months, the local model answered New York with 133 billion dollars, California with 114 and
Illinois with 34. The right answer is California with 65, New York with 22 and Texas with 16. Its query was wrong twice. It added the money of funds to that of companies, although the description of the column `who` says
never to. And it ranked only eight states that it had thought of. Nothing failed, and the answer looked right.

## Decision
- **Kinds that stay apart.** If the description of a text column says that its kinds must not be added up or mixed ("never add up", "never mix", "choose one", "take one of", "one of them"), and a query adds up, averages or
  counts the rows of this table without naming the column, the model is told. The same for "filter on it before you rank" when rows of all kinds are sorted.
- **The kind that the question names** is in the note as a ready condition, such as `who = 'Companies'`. The kinds are read from the description, so no further query is needed.
- **A ranking of a few names.** If the question asks for a ranking, and the query sorts by a list of three or more names of which the question has none, the model is told to take the list out.
- Both are notes with the result, like those of ADR-0151. The query may be right after all, so nothing is refused.
- It works for every table whose columns are described this way, also for those that people build themselves.

## Checked
All 427 queries of the ready-made dashboards were given to both checks. Two get a note: one adds up two kinds of insiders on purpose, one is filtered by a sector that has one kind only.

## What it cannot do
- A question about "European countries" may need a list that it does not name. The note says to keep it then, but a small model may take it out.
- A column whose description does not say that kinds stay apart is not noticed.

## Consequences
- Pipelines should describe such a column with one of these phrases. AGENTS.md says so.
- **Rollback:** revert the change. Nothing is stored.
