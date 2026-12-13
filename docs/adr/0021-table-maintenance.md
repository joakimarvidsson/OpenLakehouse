# 0021. Iceberg table maintenance: built-in pipeline, pyiceberg in lite, Spark compaction in full

- Status: Accepted
- Date: 2026-10-11
- Refines: ADR-0002 (Iceberg), ADR-0013 (pipelines), ADR-0014 (catalog access), ADR-0018 (Spark)

## Context
Every pipeline commit adds a snapshot, a manifest list and usually small data files. Without maintenance,
metadata grows without bound, scans open many small files, and files left behind by failed writes are never
removed. Iceberg defines three maintenance actions: expire snapshots, remove orphan files and rewrite (compact)
data files.

What exists natively (verified against the pinned versions):

| Action | pyiceberg 0.12.0 | Spark 4.1.3 + Iceberg 1.12.0 (full profile) |
|---|---|---|
| Expire snapshots | `table.maintenance.expire_snapshots()` — removes snapshots from metadata only, **deletes no files**; protects branch/tag heads | `CALL system.expire_snapshots` (deletes files) |
| Remove orphan files | **not available** | `CALL system.remove_orphan_files` (lists with Hadoop FS; needs FS credentials in the Spark server) |
| Rewrite data files | **not available** | `CALL system.rewrite_data_files` (bin-pack/sort/z-order, partial progress, deletes applied) |

The lite profile has no Spark, so expiry file deletion, orphan cleanup and compaction must be implemented on
top of pyiceberg primitives. The Spark server holds only catalog credentials (vended per table), not the
bucket root credentials that a full listing needs.

## Decision
1. **A built-in pipeline `table_maintenance`** (entry point in `openlakehouse-api`, domain `platform`) with one
   step running, per matching table, in this order: `rewrite_data_files` → `expire_snapshots` →
   `remove_orphan_files` (any subset). It is a normal pipeline run: **engineer+ only** (as every run), visible in
   run history with logs, and each table/operation is recorded in `table_maintenance_log` (status, dry run,
   detail JSON). **It is never scheduled automatically**; engineers may add a schedule like for any pipeline.
2. **Parameters** (validated at submit → 422): `tables` (`<namespace>.<table>`, wildcards `* ? [..]`),
   `operations`, `dry_run` (**default true**), `retain_last` (default 5, ≥ 1), `older_than_hours` (default 120),
   `orphan_older_than_hours` (default 72), `target_file_size_mb` (128), `min_input_files` (5),
   `compaction_engine` (`auto` = Spark when Spark Connect is configured, else pyiceberg; or `pyiceberg`/`spark`).
3. **Snapshot expiry** (both profiles): our selection keeps the last `retain_last` snapshots of every branch and
   expires only snapshots older than `older_than_hours`; snapshots referenced by any branch or tag are never
   expired. pyiceberg commits the metadata change; then the files referenced only by the expired snapshots
   (`live files before − live files after`, recomputed from committed metadata; never metadata JSON) are deleted.
4. **Orphan cleanup** (both profiles): list the table location with the platform's S3 credentials, subtract
   everything reachable (data/delete files of all snapshots, manifests, manifest lists, metadata log, statistics
   files), and delete what remains **only if older than the window** (default 72 h; never below the floor
   `Settings.orphan_min_age_s` = 1 h, so files of in-flight writes survive). Objects with unknown age are kept.
   The run is refused if the listing contains none of the table's live data files (a path-scheme mismatch must
   not make every file look orphaned), and each candidate is re-checked against freshly loaded metadata before
   deletion. Not delegated to Spark because the Spark server has no root storage credentials (ADR-0018).
5. **Compaction**: lite — pyiceberg overwrite per partition with many small files: read the partition's rows
   (deletes applied) and replace them atomically with `overwrite(rows, overwrite_filter=partition)` in one commit
   (identity, year, month and day transforms; other transforms fall back to a single whole-table commit), capped
   at `OLH_MAINTENANCE_COMPACTION_MAX_ROWS` (20 M) rows per commit; the snapshot carries
   `olh.maintenance=rewrite_data_files`. Full — Spark Connect
   `CALL lakehouse_rw.system.rewrite_data_files(table => …, strategy => 'binpack', options => map(target-file-size-bytes, min-input-files))`
   with the existing Spark Connect token (`OLH_SPARK_CONNECT_TOKEN`) through the writer catalog. Neither deletes
   the replaced files: older snapshots still reference them until expiry.
6. **Never delete live files**: expiry deletes only files unreachable from every remaining snapshot; orphan
   cleanup deletes only unreachable, old files; compaction deletes nothing. Unit tests assert this against a real
   pyiceberg table (SQLite catalog, local files) and the e2e test asserts every retained snapshot still reads.
7. **Data Explorer → Maintenance tab**: snapshot count, data files, average file size, last (non-dry) maintenance,
   history; engineers get a form (operations, dry run, retain last) that starts a run and links to it.
8. **Test-only floor**: `OLH_ENVIRONMENT=test` allows `OLH_MAINTENANCE_ORPHAN_MIN_AGE_S` below 1 h (the acceptance
   stack uses 10 s so the e2e test can delete a freshly planted orphan). Any other environment clamps it to 1 h.

## Backups
`scripts/backup.sh` copies the warehouse bucket online. Expiring snapshots removes those points from time travel
**and** from every backup taken afterwards; take a backup first if they matter. Do not run maintenance with
`dry_run=false` while a backup is copying objects: objects deleted between the backup's listing and its copy make the
copy fail or leave the checksum manifest naming files that are not in the archive. Compaction only adds files and is
harmless to a running backup, but the backup may then hold both the old and the new files. See docs/operations.md.

## Consequences
- Lite compaction rewrites a whole partition in memory (bounded by the row cap); large partitions need Spark.
- Lite compaction does not do sort/z-order; Spark does if called directly.
- pyiceberg's overwrite commits two snapshots atomically in one metadata commit (a delete, then an append), so
  time travel to the intermediate delete snapshot shows the partition empty. Spark's rewrite commits a single
  `replace` snapshot. Current reads are never affected.
- The maintenance log is per table and survives restarts; it is not part of the Iceberg metadata.

## Tests
`apps/api/tests/test_maintenance.py`, `tests/e2e/test_09_dashboards_maintenance.py` (RBAC and validation, dry run
changes nothing, expiry to 5 snapshots with data unchanged, compaction reduces files with pyiceberg in lite and
Spark in full, planted orphan kept while young then removed, all referenced files kept).
