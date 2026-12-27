# 0182. Rebuild the catalog from the storage

- Status: Accepted
- Date: 2026-12-27

## Context
The catalog knows which metadata file of each table is the current one. When its database was damaged, the runbook could only restore a whole backup, and everything written since that backup was lost, although all of it was
still in the object storage. Every Iceberg metadata file has the columns, the partitions and the snapshots of its table.

## Decision
- `openlakehouse-api rebuild-catalog` looks for tables in the storage that the catalog does not have. It lists them, and **changes nothing without `--apply`**. With it, the tables are registered with the call that the
  Iceberg catalog protocol has for this.
- **It never touches a table that the catalog knows,** and it never writes, moves or deletes a file in the storage.
- **The time of the last change inside the file decides which version is current.** The number in the name starts again when a table is made again under its name, and the time of the file is that of the copy after a restore.
- What cannot be used is listed with the reason: unreadable metadata, data that was deleted, a table that was moved.
  Where two versions could be the last one, because a write lost against another one, the list says so.
- Sign-ins of people that the new catalog does not know are deleted, and each person gets a new one with the next query. Restrictions and shares of schemas are applied again.
- The old database is renamed in the runbook, not deleted, so that the step can be undone.
- `ensure_namespace` gives a schema without a comment its comment back.

## Alternatives
- Copying the database of the catalog more often: helps against a lost disk, but copies the damage of a bad change.
- Finding the last metadata file with a file such as `version-hint.text`: only file system catalogs write it.
- Doing it by itself when tables are missing: a table that was deleted on purpose would come back.

## Consequences
- After a loss of the catalog, only the names of renamed tables and the comments of schemas (until the next run) are lost.
- A deleted table comes back when its files are still there. The list has to be read, and `--skip` leaves tables out.
- All metadata files of missing tables are read. 285 tables took 3 seconds to list and 16 to register on a small machine.
- The acceptance run loses the database of the catalog on purpose and compares the data before and after.
- **Rollback:** go back to the version before. Tables that were registered stay, they are normal tables.
