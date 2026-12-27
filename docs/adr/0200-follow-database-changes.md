# 0200. Follow the changes of a PostgreSQL table

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0016 (ingestion connectors)

## Context
`ingest_sql` copies a table, or the rows whose `updated_at` or number is greater than last time. It never learns that a row was deleted, and a change that does not touch the chosen column is missed. The usual answer, Debezium with
Kafka, is three more services to run for what is often one small database.

## Decision
A new pipeline, `ingest_changes`, keeps a Bronze table equal to a PostgreSQL table. It uses PostgreSQL's own logical decoding (`pgoutput`), so there is nothing to install on either side.

- **The first run copies the table.** The replication slot is made before the copy, so what changes meanwhile is in the log.
- **Later runs take only the keys of changed rows from the log,** and read those rows from the table as they are now, in the same way as the first copy. A key without a row was deleted. So types never differ between the copy and
  the changes, long values that did not change are not missing, and a change that is read twice does no harm.
- **The rows and the deletions go into one commit.** Iceberg keeps the versions before it, so going back works as for any table.
- **The slot moves only after the commit.** A run that stops half-way is repeated. It also moves when only other tables changed, or the database would keep its log for ever.
- **The whole table is copied again** when a column was added (older rows may have a value there), when the table was emptied, when more than 50,000 keys changed at once, or when the database no longer has the log.
- **The owner of the database decides.** The platform makes only its slot. The publication and the right to read the log are for the owner to give, and a run that lacks something says which command to run.
- **A slot that nobody reads fills the disk of the database.** If the first copy fails, the slot is dropped. `stop` drops it on purpose.

## Checked
Against PostgreSQL 17 with an account that may only read: new, changed and deleted rows, changed keys, keys of several columns and of nine types, an emptied table, a new column, a run that stops before the slot moves, and changes by
another program during the copy and five runs. After each, both tables are equal value by value. On a table of a million rows the copy took 3.4 seconds and 20,000 changed rows took 1.3 to 1.7 seconds.

## What it cannot do
- Between two runs only the last state of a row counts. A row that was added and deleted in between is never seen.
- MySQL, tables without a primary key, tables with row security for this account, and publications with a filter on rows are refused.
- It is not streaming: a schedule decides how fresh the table is.
- Two installations must not share a slot. Someone who restores a backup next to the original has to turn off the schedule in one of them.

## Consequences
- `capabilities` now has following changes as implemented, and streaming apart from it as planned.
- **Rollback:** run the pipeline with `stop`, then revert the change. The Bronze table stays, and `ingest_sql` works as before.
