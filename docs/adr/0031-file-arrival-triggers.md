# 0031. File-arrival triggers on the landing zone

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0016 (connectors and landing zone), ADR-0027 (table-change triggers)

## Context
M2 lists file-arrival sensors: the incremental file-ingestion pattern, where dropping a file into a folder ingests it without
anyone starting a run. Uploads already land in `s3://<warehouse>/landing/` (ADR-0016) and `ingest_file` reads a
landing path or glob into Bronze. The scheduler is already the single trigger authority in both profiles
(ADR-0017) and polls the catalog for table changes (ADR-0027).

## Decision
1. **A third trigger type.** A schedule gets exactly one of `cron`, `watch_tables` or `watch_path`
   (`landing/<folder>/<glob>`, `*` only in the file name). `trigger_type="file"`; new column `watch_path`.
2. **One run per file, oldest first.** Every `OLH_SENSOR_INTERVAL_S` the scheduler lists the folder (one level,
   allowed extensions, case-sensitive glob) and queues files it has not seen. On every tick, while the schedule
   has no queued or running run, it submits the oldest queued file as a run with `source` set to that file
   (trigger `file`, triggered by `file:<schedule>`). Runs of one schedule never overlap, so appends stay ordered.
3. **Exactly-once bookkeeping in the schedule.** `watch_state` holds `seen` (present files already handled) and
   `pending` (the queue), committed in the same transaction as the submitted run. The first check is a baseline:
   files already present are not ingested (run the pipeline by hand for those). A deleted file is forgotten, so
   the same name uploaded again later is ingested again; a queued file deleted before its turn is dropped. A
   failed run is not re-queued (its own retry policy applies). At most 10,000 files are tracked per schedule.
4. **Only pipelines that take a file.** The pipeline must declare a `source` parameter and the schedule's params
   must not set it; params are validated with the watched path as `source` at creation. Manual "run now" is refused
   for file schedules (there is no file to give it).
5. **No new infrastructure.** Polling with the platform S3 credentials the landing zone already uses; no bucket
   notifications, queues or extra services. S3 object writes are atomic, so a listed file is complete.

## Consequences
- Drop-folder ingestion works in both profiles, from the UI (Schedules → Trigger: File arrival) or the API.
- Latency is up to one sensor interval plus queueing; throughput is one file per run. Folders that receive
  thousands of files per minute need a batch pattern (a cron schedule with a glob) instead.
- Tests: `apps/api/tests/test_file_triggers.py` (state machine, scheduler, listing, API) and
  `tests/e2e/test_18_file_triggers.py` (uploads through the API, runs `ingest_file`, rows in Bronze).
