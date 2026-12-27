"""Lite-profile scheduler: cron schedules, delayed retries and backfills.

A single background thread ticks every ``OLH_SCHEDULER_TICK_S`` seconds and

1. dispatches queued runs that are due (retries whose back-off elapsed, runs queued before a restart),
2. fires schedules whose ``next_run_at`` has passed,
3. advances backfills one window at a time,
4. queues refreshes of dashboards whose refresh cron is due (as the dashboard owner, ADR-0020),
5. every ``OLH_SENSOR_INTERVAL_S`` checks table-change triggers (ADR-0027): a schedule with
   ``trigger_type="table"`` fires when any watched Iceberg table has a new current snapshot since the last check.
   The first check only records a baseline; a commit made by a run of the same schedule never re-fires it (no
   loops when a pipeline writes a table it watches); while the schedule's previous run is still active the
   change is kept pending and fires after that run ends.
6. checks file-arrival triggers (ADR-0031) on the same interval: a schedule with ``trigger_type="file"`` lists
   ``landing/<folder>/<glob>`` and queues every file it has not seen; on every tick, while the schedule has no
   active run, the oldest queued file is submitted as one run with ``source`` set to that file. The first check
   only records what is already there.

Missed fire times (platform down) are coalesced: an overdue schedule fires once, then its next
fire time is computed from *now*. A schedule whose previous run is still queued or running is
skipped for that tick (``skipped_count``), so runs of one schedule never overlap.
The scheduler is the trigger authority in both profiles (ADR-0017): with ``OLH_EXECUTOR=dagster`` it
dispatches runs to Dagster instead of the local thread pool and also reconciles launched runs with
Dagster's run status on every tick. Dagster's own schedules and sensors are not used.
"""

from __future__ import annotations

import fnmatch
import logging
import posixpath
import threading
from collections.abc import Callable, Iterable
from datetime import date, timedelta

from sqlalchemy import desc, select

from ..config import get_settings
from ..db import Backfill, PipelineRun, Schedule, session_scope, utcnow
from .cron import Cron
from .dagster_client import DagsterError
from .runner import PipelineRunner, runner

log = logging.getLogger(__name__)

ACTIVE = ("queued", "running")

# (snapshot id or "" when the table does not exist, run id recorded on that snapshot or None)
SnapshotInfo = tuple[str, str | None]
SnapshotReader = Callable[[Iterable[str]], dict[str, SnapshotInfo]]


def env_key(environment: str | None, table: str) -> str:
    """Key of a watched table: ``ns.table`` in prod, ``<env>:ns.table`` in another environment (ADR-0034)."""
    return table if (environment or "prod") == "prod" else f"{environment}:{table}"


def current_snapshots(tables: Iterable[str]) -> dict[str, SnapshotInfo]:
    """Current snapshot of each ``ns.table`` (or ``<env>:ns.table``) through the pipelines' catalog of its
    environment (one metadata load per table)."""
    from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError

    from ..lakehouse.catalog import get_catalog

    out: dict[str, SnapshotInfo] = {}
    for t in tables:
        env, _, name = t.rpartition(":")
        cat = get_catalog("write", env or "prod")  # readers cannot see restricted schemas (ADR-0086)
        try:
            snap = cat.load_table(name).current_snapshot()
        except (NoSuchTableError, NoSuchNamespaceError):
            out[t] = ("", None)
            continue
        if snap is None:
            out[t] = ("", None)
        else:
            run_id = snap.summary.get("olh.run_id") if snap.summary is not None else None
            out[t] = (str(snap.snapshot_id), run_id)
    return out


def changed_tables(
    watch: list[str], seen: dict[str, str], current: dict[str, SnapshotInfo], own_runs: set[str]
) -> tuple[list[str], dict[str, str]]:
    """Tables with a new snapshot not written by one of ``own_runs``, and the state to store afterwards.

    A table not in ``seen`` gets a baseline and does not count as changed. A table that disappears is recorded
    as missing and does not fire; it fires again when it reappears with data.
    """
    changed: list[str] = []
    state: dict[str, str] = {}
    for t in watch:
        snap, run_id = current.get(t, ("", None))
        state[t] = snap
        if t not in seen or snap == seen[t] or not snap:
            continue
        if run_id is not None and run_id in own_runs:
            continue
        changed.append(t)
    return changed, state


# (path "landing/<folder>/<file>", modification time in seconds)
FileInfo = tuple[str, float]
FileLister = Callable[[str], list[FileInfo]]
MAX_TRACKED_FILES = 10_000


def list_landing(pattern: str) -> list[FileInfo]:
    """Files directly in the folder of ``pattern`` (``landing/<folder>/<glob>``) whose name matches the glob."""
    from pyarrow import fs

    from ..landing import ALLOWED_EXT, folder_key, platform_s3

    folder, glob = pattern.rsplit("/", 1)
    key = folder_key(folder)
    infos = platform_s3().get_file_info(fs.FileSelector(key, allow_not_found=True, recursive=False))
    out: list[FileInfo] = []
    for i in infos:
        name = posixpath.basename(i.path)
        if i.type != fs.FileType.File or not name.lower().endswith(ALLOWED_EXT):
            continue
        if fnmatch.fnmatchcase(name, glob):
            out.append((i.path.split("/", 1)[1], i.mtime.timestamp() if i.mtime else 0.0))
    return out


def new_files(files: list[FileInfo], state: dict | None) -> tuple[list[str], dict]:
    """Files not seen before (oldest first) and the state to store. The first call only records a baseline.

    ``seen`` is the set of present files already handled (files that disappear are forgotten, so a file uploaded
    again under the same name later counts as new); ``pending`` keeps queued files across checks.
    """
    present = {path for path, _ in files}
    if not state or "seen" not in state:
        return [], {"seen": sorted(present)[:MAX_TRACKED_FILES], "pending": []}
    seen, pending = set(state.get("seen", [])), list(state.get("pending", []))
    fresh = [p for p, _ in sorted(files, key=lambda f: (f[1], f[0])) if p not in seen and p not in pending]
    room = max(0, MAX_TRACKED_FILES - len(pending))
    if len(fresh) > room:
        log.warning("file trigger: %d new files exceed the %d tracked; the rest wait", len(fresh), MAX_TRACKED_FILES)
        fresh = fresh[:room]
    pending.extend(fresh)
    pending = [p for p in pending if p in present]  # deleted before it ran: nothing to ingest
    seen = (seen & present) | set(fresh)
    return fresh, {"seen": sorted(seen)[:MAX_TRACKED_FILES], "pending": pending}


def backfill_windows(start: date, end: date, unit: str, size: int = 1) -> list[tuple[date, date]]:
    """Split ``[start, end]`` (inclusive) into consecutive windows of ``size`` days/weeks/months.

    Month windows are calendar-aligned (a window ends on a month's last day); day and week windows
    count from ``start``. The last window is clipped to ``end``.
    """
    if end < start:
        raise ValueError("end must not be before start")
    if size < 1:
        raise ValueError("size must be >= 1")
    out: list[tuple[date, date]] = []
    cur = start
    while cur <= end:
        if unit == "day":
            nxt = cur + timedelta(days=size)
        elif unit == "week":
            nxt = cur + timedelta(weeks=size)
        elif unit == "month":
            m = cur.month - 1 + size
            y = cur.year + m // 12
            nxt = date(y, m % 12 + 1, 1)
        else:
            raise ValueError("unit must be day, week or month")
        out.append((cur, min(nxt - timedelta(days=1), end)))
        cur = nxt
    return out


class Scheduler:
    def __init__(
        self,
        r: PipelineRunner | None = None,
        snapshots: SnapshotReader | None = None,
        lister: FileLister | None = None,
    ) -> None:
        self.runner = r or runner()
        self.snapshots = snapshots or current_snapshots
        self.lister = lister or list_landing
        self._last_sensor_check = None
        self._last_file_check = None
        self._last_grants_check = None
        self._last_new_tables_check = utcnow()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_tick = None
        self.last_error: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="olh-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        tick = get_settings().scheduler_tick_s
        while not self._stop.is_set():
            try:
                self.tick()
                self.last_error = None
            except Exception as e:  # noqa: BLE001 — the loop must survive a bad tick
                self.last_error = str(e)
                log.exception("scheduler tick failed")
            self._wake.wait(tick)
            self._wake.clear()

    def tick_soon(self) -> None:
        """Ask the loop to tick now instead of waiting for the next interval."""
        self._wake.set()

    def tick(self) -> None:
        self.last_tick = utcnow()
        self._show_new_schemas()
        if self.runner.executor == "dagster":
            try:
                self.runner.reconcile()
            except DagsterError as e:
                log.warning("reconciliation with Dagster skipped this tick: %s", e)
        self.runner.dispatch_due()
        self._fire_schedules()
        self._check_table_triggers()
        self._check_file_triggers()
        self._advance_backfills()
        self.runner.dispatch_due()
        self._refresh_dashboards()
        self._ask_questions()
        self._check_metric_alerts()
        self._explain_failures()
        self._read_new_tables()
        self._tell_outside()

    @staticmethod
    def _tell_outside() -> None:
        """Failed runs and alerts go to the destinations an admin set up (ADR-0202), on their own worker threads."""
        from ..notify import tell

        tell()

    def _read_new_tables(self) -> None:
        """What runs wrote since the last look: the assistant reads the columns now, not with the next question."""
        from ..assistant import learn_columns

        now = utcnow()
        with session_scope() as db:
            ended = db.scalar(
                select(PipelineRun.id).where(PipelineRun.finished_at >= self._last_new_tables_check).limit(1)
            )
        # While it is reading already, the next tick looks again.
        if not ended or learn_columns(new_only=True):
            self._last_new_tables_check = now - timedelta(seconds=5)  # a run sets its end a moment before it is saved

    def _show_new_schemas(self) -> None:
        """While a schema is restricted, readers need a grant on every new one (ADR-0086)."""
        from ..lakehouse.restricted import sync

        now = utcnow()
        if self._last_grants_check and (now - self._last_grants_check).total_seconds() < 60:
            return
        self._last_grants_check = now
        try:
            sync()
        except Exception:  # noqa: BLE001 - Polaris may be restarting; schedules must go on
            log.exception("could not update what readers may read")

    @staticmethod
    def _explain_failures() -> None:
        """The assistant looks into failed runs nobody was watching (ADR-0071), on the same worker thread."""
        from ..failures import explain_due

        explain_due()

    @staticmethod
    def _ask_questions() -> None:
        """Questions people have the assistant answer on a schedule (ADR-0069), on their own worker thread."""
        from ..agent_tasks import fire_due_tasks

        fire_due_tasks()

    @staticmethod
    def _check_metric_alerts() -> None:
        """Limits people set on metrics (ADR-0097), as their owner on a worker thread."""
        from ..metric_alerts import fire_due_alerts

        fire_due_alerts()

    @staticmethod
    def _refresh_dashboards() -> None:
        """Dashboards with a refresh cron (ADR-0020) are refreshed as their owner on a small worker pool."""
        from ..dashboards import fire_due_refreshes

        fire_due_refreshes()

    def _fire_schedules(self) -> None:
        now = utcnow()
        with session_scope() as db:
            due = db.scalars(
                select(Schedule)
                .where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)
                .with_for_update(skip_locked=True)
            ).all()
            for sc in due:
                busy = db.scalar(
                    select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.status.in_(ACTIVE))
                )
                if sc.pipeline not in self.runner.pipelines:
                    log.warning("schedule %s: pipeline %s not installed; skipping", sc.name, sc.pipeline)
                    sc.skipped_count += 1
                elif busy:
                    sc.skipped_count += 1
                else:
                    try:
                        sc.last_run_id = self.runner.submit(
                            sc.pipeline,
                            sc.params,
                            f"schedule:{sc.name}",
                            trigger="schedule",
                            max_retries=sc.max_retries,
                            retry_delay_s=sc.retry_delay_s,
                            schedule_id=sc.id,
                            environment=sc.environment or "prod",
                            db=db,
                        )
                        sc.last_fired_at = now
                    except (ValueError, TypeError) as e:
                        log.warning("schedule %s: invalid params: %s", sc.name, e)
                        sc.skipped_count += 1
                sc.next_run_at = Cron.parse(sc.cron).next_after(now, sc.timezone)
            db.commit()

    def _check_table_triggers(self, force: bool = False) -> None:
        now = utcnow()
        interval = get_settings().sensor_interval_s
        if (
            not force
            and self._last_sensor_check is not None
            and (now - self._last_sensor_check).total_seconds() < interval
        ):
            return
        self._last_sensor_check = now
        with session_scope() as db:
            sensors = db.scalars(
                select(Schedule)
                .where(Schedule.enabled.is_(True), Schedule.trigger_type == "table")
                .with_for_update(skip_locked=True)
            ).all()
            if not sensors:
                return
            watched = sorted({env_key(sc.environment, t) for sc in sensors for t in (sc.watch_tables or [])})
            try:
                current = self.snapshots(watched)
            except Exception as e:  # noqa: BLE001 — catalog outage: try again next interval, keep state
                log.warning("table triggers: could not read snapshots: %s", e)
                return
            for sc in sensors:
                sc.last_checked_at = now
                mine = {
                    t: current[env_key(sc.environment, t)]
                    for t in (sc.watch_tables or [])
                    if env_key(sc.environment, t) in current
                }
                busy = db.scalar(
                    select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.status.in_(ACTIVE))
                )
                if busy:
                    continue  # keep the stored state: a pending change fires once the run has finished
                writers = {mine[t][1] for t in (sc.watch_tables or []) if t in mine and mine[t][1]}
                own = (
                    set(
                        db.scalars(
                            select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.id.in_(writers))
                        ).all()
                    )
                    if writers
                    else set()
                )
                changed, state = changed_tables(sc.watch_tables or [], dict(sc.watch_state or {}), mine, own)
                if changed and sc.pipeline not in self.runner.pipelines:
                    log.warning("table trigger %s: pipeline %s not installed; skipping", sc.name, sc.pipeline)
                    sc.skipped_count += 1
                elif changed:
                    try:
                        sc.last_run_id = self.runner.submit(
                            sc.pipeline,
                            sc.params,
                            f"table:{sc.name}",
                            trigger="table",
                            max_retries=sc.max_retries,
                            retry_delay_s=sc.retry_delay_s,
                            schedule_id=sc.id,
                            environment=sc.environment or "prod",
                            db=db,
                        )
                        sc.last_fired_at = now
                        log.info("table trigger %s fired by %s", sc.name, ", ".join(changed))
                    except (ValueError, TypeError) as e:
                        log.warning("table trigger %s: invalid params: %s", sc.name, e)
                        sc.skipped_count += 1
                sc.watch_state = state
            db.commit()

    def _check_file_triggers(self, force: bool = False) -> None:
        now = utcnow()
        interval = get_settings().sensor_interval_s
        scan = force or self._last_file_check is None or (now - self._last_file_check).total_seconds() >= interval
        with session_scope() as db:
            sensors = db.scalars(
                select(Schedule)
                .where(Schedule.enabled.is_(True), Schedule.trigger_type == "file")
                .with_for_update(skip_locked=True)
            ).all()
            if not sensors:
                return
            if scan:
                self._last_file_check = now
            for sc in sensors:
                state = dict(sc.watch_state or {})
                if scan and sc.watch_path:
                    try:
                        files = self.lister(sc.watch_path)
                    except Exception as e:  # noqa: BLE001 — storage outage: try again next interval, keep state
                        log.warning("file trigger %s: could not list %s: %s", sc.name, sc.watch_path, e)
                    else:
                        fresh, state = new_files(files, state)
                        sc.last_checked_at = now
                        if fresh:
                            log.info("file trigger %s: %d new file(s)", sc.name, len(fresh))
                pending = list(state.get("pending", []))
                busy = db.scalar(
                    select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.status.in_(ACTIVE))
                )
                if pending and not busy:
                    path = pending.pop(0)
                    if sc.pipeline not in self.runner.pipelines:
                        log.warning("file trigger %s: pipeline %s not installed; skipping", sc.name, sc.pipeline)
                        sc.skipped_count += 1
                    else:
                        try:
                            sc.last_run_id = self.runner.submit(
                                sc.pipeline,
                                {**(sc.params or {}), "source": path},
                                f"file:{sc.name}"[:64],
                                trigger="file",
                                max_retries=sc.max_retries,
                                retry_delay_s=sc.retry_delay_s,
                                schedule_id=sc.id,
                                environment=sc.environment or "prod",
                                db=db,
                            )
                            sc.last_fired_at = now
                            log.info("file trigger %s fired for %s", sc.name, path)
                        except (ValueError, TypeError) as e:
                            log.warning("file trigger %s: invalid params for %s: %s", sc.name, path, e)
                            sc.skipped_count += 1
                    state["pending"] = pending
                sc.watch_state = state
            db.commit()

    def _advance_backfills(self) -> None:
        with session_scope() as db:
            running = db.scalars(
                select(Backfill).where(Backfill.status == "running").with_for_update(skip_locked=True)
            ).all()
            for bf in running:
                latest = db.scalar(
                    select(PipelineRun)
                    .where(PipelineRun.backfill_id == bf.id)
                    .order_by(desc(PipelineRun.backfill_index), desc(PipelineRun.attempt), desc(PipelineRun.created_at))
                    .limit(1)
                )
                if latest is None:
                    nxt_index = 0
                elif latest.status in ACTIVE:
                    continue
                elif latest.status == "succeeded":
                    bf.completed = (latest.backfill_index or 0) + 1
                    nxt_index = bf.completed
                elif latest.status == "cancelled":
                    bf.status, bf.finished_at = "cancelled", utcnow()
                    continue
                else:  # failed, retries exhausted (a pending retry would be the latest, queued)
                    bf.status, bf.finished_at = "failed", utcnow()
                    bf.error = f"window {latest.backfill_index}: {latest.error}"
                    continue
                if nxt_index >= len(bf.windows):
                    bf.status, bf.finished_at = "succeeded", utcnow()
                    continue
                if bf.pipeline not in self.runner.pipelines:
                    bf.status, bf.finished_at, bf.error = "failed", utcnow(), f"Unknown pipeline {bf.pipeline}"
                    continue
                w_start, w_end = bf.windows[nxt_index]
                params = {**bf.params, bf.start_param: w_start, bf.end_param: w_end}
                self.runner.submit(
                    bf.pipeline,
                    params,
                    bf.created_by,
                    trigger="backfill",
                    max_retries=bf.max_retries,
                    retry_delay_s=bf.retry_delay_s,
                    backfill_id=bf.id,
                    backfill_index=nxt_index,
                    environment=bf.environment or "prod",
                    db=db,
                )
            db.commit()


_scheduler: Scheduler | None = None


def scheduler() -> Scheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler()
    return _scheduler
