# 0138. A table search brings the columns

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0049 (search by meaning), ADR-0045 (workspace agent), ADR-0134 (joins)

## Context
The assistant looks for tables, reads the description of each one, and then writes a query. On a computer without a graphics card each step of the local model takes about a
minute. A question over two sources took 13 steps and 17 minutes, and three of the first seven only read columns. The model also skipped the table that completes the answer,
because the search did not say what it joins to.

## Decision
- `find_tables` gives the assistant the columns of the three best tables, with the tables they join to, seven in all, and the conditions to join them on.
- Only names and types, 40 columns for each table at most. Descriptions stay in `describe_table`, which is still there for what a column means.
- **Per person means divided by the population.** When the question asks for a value per person, inhabitant or head, the table with a column `population` is among them, and the
  answer to the search says so. Without it the model answered that harvests are not known for single people.
- It is read as the user, so nothing is named that the user cannot see.
- Connected apps get the same result as before. Their models are large, and they read what they need.
- A query that fails is also told when its join compares different codes. Before, only a query that ran was.

## Alternatives
- Put the whole catalog in the instructions: too long for a small model with a handful of sources.
- Let `describe_table` take several tables: the model has to know which, and that is what it does not know.

## Consequences
- The answer to a search is about 500 tokens longer, and shorter than one description of a table.
- **Rollback:** revert the change. Nothing is stored.
