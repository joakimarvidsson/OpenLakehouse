"""Lite-profile scheduler: cron schedules, delayed retries and backfills.

A single background thread ticks every ``OLH_SCHEDULER_TICK_S`` seconds and

1. dispatches queued runs that are due (retries whose back-off elapsed, runs queued before a restart),
2. fires schedules whose ``next_run_at`` has passed,
3. advances backfills one window at a time,
4. queues refreshes of dashboards whose refresh cron is due (as the dashboard owner, ADR-0020).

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
from datetime import date, timedelta

from sqlalchemy import desc, select

from ..config import get_settings
from ..db import Backfill, PipelineRun, Schedule, session_scope, utcnow
from .cron import Cron
from .dagster_client import DagsterError
from .runner import PipelineRunner, runner

log = logging.getLogger(__name__)

ACTIVE = ("queued", "running")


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
    def __init__(self, r: PipelineRunner | None = None) -> None:
        self.runner = r or runner()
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
