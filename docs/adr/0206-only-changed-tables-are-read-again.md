# 0206. Only tables that changed are read again

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0035 (each person's own catalog identity), ADR-0086 (restricted schemas)

## Context
The start page, the search, the search by meaning and the table list of the SQL editor want the columns, the comment and the size of every table. The catalog sends the whole metadata of a table for that. With the 430 tables of all
pipelines loaded, the start page took 2.0 seconds, the search 3.2 (it asked for one table after the other) and the table list 2.2 to 5.9.

## Decision
- One reader for all four, `lakehouse/outline.py`. It keeps what a table looks like (columns, descriptions, comment, last change, rows) together with the mark (ETag) that the catalog sent.
- Each table is still asked for every time, with the identity of the caller, and with the mark. The catalog answers "not modified" or sends the new metadata. Nothing is shown because it was cached: without an answer for this
  caller there is no outline.
- No keys to the files are requested, because nothing here reads them.
- One table that cannot be read is left out, and the others are shown.

## Consequences
- All 430 tables in about 0.8 seconds after the first time, on the same machine. A change is visible at once.
- Rights depend on the catalog checking them before it compares the mark. Polaris 1.10 does: `tests/e2e/test_26_restricted.py` shows the right mark as a reader who may not see the table and gets 403. The test guards upgrades.
- A catalog that sends no marks works as before. Memory is a few kilobytes per table, for 20,000 tables at most.
- Not chosen: keeping lists for a few minutes. That is faster still, but shows tables to somebody who has just lost the right to see them.
