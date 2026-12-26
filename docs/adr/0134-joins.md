# 0134. How the tables fit together

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0013 (pipeline plugins), ADR-0045 (workspace agent), ADR-0103 (lookups of metrics), ADR-0125 (countries as a location dimension)

## Context
Twelve pipelines build star schemas from real data, and some of them share their dimensions: farm goods, European economies and the figures of the World Bank are about the
same countries, and a harvest has a price. Only the comments of single columns said so. Whoever wanted to compare two sources had to read them all, and a model had to guess
from names that look alike, such as `country_code`, which is a code of two letters in one table and of three in another.

## Decision
- **A pipeline names its joins** in a new optional field of the plugin contract: `Join(table, to, column, to_column)`. The other table may belong to another pipeline.
- **The lookups of metrics are joins too.** That is how the platform knows the joins of tables that people made themselves.
- **People see them** on the page of a table, under **Joins with**, in both directions. **Query both** opens a query with the join in the SQL editor.
- **Assistants get them with the columns.** `describe_table` returns `joins`, also to connected apps. The SQL assistant gets the dimensions of the tables that it was given, and
  the conditions to join them on.
- **A ready-made dashboard shows what it is for**: **Harvests, prices and people** joins farm goods of the USDA with prices and people of the World Bank.
- **Only tables that exist and that the user may see are named.**
- **The end-to-end tests join every pair** on real rows: the key has to be there once in the dimension, and inside one source every row has to find its dimension.
- **A query that joins over different codes is told so.** `run_sql` compares the columns that a query joins on with the known joins. If they contradict them, the result has a
  `note` with the right joins, and the assistant is told not to use it. A proposed query goes back once. Columns that no join names, such as a year, are left alone. The first
  local model that was asked joined a code of two letters to one of three, found nothing, and said that there is no such data.
- **Without a detour.** Two tables that both join a third can be compared directly, so the note names the two columns. A small model that was sent over the countries to join central banks with the
  economies of the OECD wrote the same wrong query five times (2026-12-26).
- **Two evaluation cases** ask for the wheat harvest per inhabitant, on real figures of the USDA and the World Bank. They have a trap: `CH` is China for the USDA and
  Switzerland for the World Bank, so only the declared join gives the right 99.4 kg.

## Alternatives
- Guess joins from names and values: it costs a scan of each pair, and finds many that mean nothing, such as two columns `year`.
- Foreign keys in the catalog: Iceberg has none.
- Tell the model in its instructions: longer instructions for every question, and out of date with the next pipeline.

## Consequences
- A join has one column on each side. Tables that share only a day or a month are not listed.
- Tables made by SQL models have joins only if a metric names them.
- **Rollback:** revert the change. Nothing is stored.
