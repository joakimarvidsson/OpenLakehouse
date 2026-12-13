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

Missed fire times (platform down) are coalesced: an overdue schedule fires once, then its next
fire time is computed from *now*. A schedule whose previous run is still queued or running is
skipped for that tick (``skipped_count``), so runs of one schedule never overlap.
The scheduler is the trigger authority in both profiles (ADR-0017): with ``OLH_EXECUTOR=dagster`` it
dispatches runs to Dagster instead of the local thread pool and also reconciles launched runs with
Dagster's run status on every tick. Dagster's own schedules and sensors are not used.
"""

from __future__ import annotations

import logging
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


def current_snapshots(tables: Iterable[str]) -> dict[str, SnapshotInfo]:
    """Current snapshot of each ``ns.table`` through the reader catalog (one metadata load per table)."""
    from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError

    from ..lakehouse.catalog import get_catalog

    cat = get_catalog("read")
    out: dict[str, SnapshotInfo] = {}
    for t in tables:
        try:
            snap = cat.load_table(t).current_snapshot()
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
    def __init__(self, r: PipelineRunner | None = None, snapshots: SnapshotReader | None = None) -> None:
        self.runner = r or runner()
        self.snapshots = snapshots or current_snapshots
        self._last_sensor_check = None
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
        if self.runner.executor == "dagster":
            try:
                self.runner.reconcile()
            except DagsterError as e:
                log.warning("reconciliation with Dagster skipped this tick: %s", e)
        self.runner.dispatch_due()
        self._fire_schedules()
        self._check_table_triggers()
        self._advance_backfills()
        self.runner.dispatch_due()
        self._refresh_dashboards()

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
            watched = sorted({t for sc in sensors for t in (sc.watch_tables or [])})
            try:
                current = self.snapshots(watched)
            except Exception as e:  # noqa: BLE001 — catalog outage: try again next interval, keep state
                log.warning("table triggers: could not read snapshots: %s", e)
                return
            for sc in sensors:
                sc.last_checked_at = now
                busy = db.scalar(
                    select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.status.in_(ACTIVE))
                )
                if busy:
                    continue  # keep the stored state: a pending change fires once the run has finished
                writers = {current[t][1] for t in (sc.watch_tables or []) if t in current and current[t][1]}
                own = (
                    set(
                        db.scalars(
                            select(PipelineRun.id).where(PipelineRun.schedule_id == sc.id, PipelineRun.id.in_(writers))
                        ).all()
                    )
                    if writers
                    else set()
                )
                changed, state = changed_tables(sc.watch_tables or [], dict(sc.watch_state or {}), current, own)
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
                            db=db,
                        )
                        sc.last_fired_at = now
                        log.info("table trigger %s fired by %s", sc.name, ", ".join(changed))
                    except (ValueError, TypeError) as e:
                        log.warning("table trigger %s: invalid params: %s", sc.name, e)
                        sc.skipped_count += 1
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
                    db=db,
                )
            db.commit()


_scheduler: Scheduler | None = None


def scheduler() -> Scheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler()
    return _scheduler
