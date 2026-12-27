# 0190. The assistant notices rows that do not say what they are about

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0083 (groups that a query does not return), ADR-0151 (does the query answer the question)

## Context
Asked for the three bachelor's degrees that pay the most, `bonsai-2:9b` selected the level of the degree and the earnings, and got "bachelor" three times. It answered that the data has only one degree. The table had the
code of the subject and a declared join to its name. The model did not look for it, because the result seemed to have a name.

## Decision
- After a query of the assistant, rows with the same texts and dates but other numbers get a note: these rows do not say what they are about, and these columns of the table tell them apart. The columns come from the
  description of the tables, so the note names the code whose join is declared.
- No note for one row, for rows of numbers alone, for rows that are the same in all columns, for `SELECT *`, and where the table has nothing else to offer.
- It is a note, not an error: some lists are meant so.
- **Tables of facts also have names beside codes**, in the colleges, health and county profiles. New ones get them from the start.
- The evaluation case `best_degrees` has the real figures of the College Scorecard, with codes only.

## Alternatives
- Joining names to every result by itself: changes what the query says, and the user sees another query than the one that ran.
- Only names in all tables: does not help with the tables that people make.

## Consequences
- One look at the description of a table more, only when rows are alike.
- **Rollback:** go back to the version before. Nothing is stored.
