"""Run dispatch for both execution backends (ADR-0013, ADR-0017).

Runs are persisted in Postgres (status, steps, logs, quality, lineage) so history survives
restarts; the control plane is the run of record in every profile. Step execution itself lives in
:mod:`.execution` and is shared by both backends:

- ``OLH_EXECUTOR=inprocess`` (lite, default): runs execute on this process's thread pool. Runs left
  ``running`` by a crash are marked failed at startup.
- ``OLH_EXECUTOR=dagster`` (full profile): :meth:`PipelineRunner.dispatch` launches the pipeline's
  Dagster job over GraphQL with the control-plane run id in its run config. The Dagster job claims the
  run with the same atomic ``queued → running`` update and runs the same step code. Runs still
  ``queued``/``running`` are reconciled against Dagster's run status at startup and on every
  scheduler tick instead of being failed blindly.

Retries are new runs linked by ``retry_of`` (the first run of the chain) with ``attempt`` counting
up, delayed by ``not_before`` with exponential back-off. Delayed and restart-surviving queued runs
are dispatched by the scheduler loop (``scheduler.py``), which stays the trigger authority in both
profiles. One API process per deployment is assumed: dispatch is de-duplicated in-process.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import select, update

from ..config import get_settings
from ..db import PipelineRun, RunLog, RunStep, session_scope, utcnow
from .base import Pipeline
from .dagster_client import TERMINAL, DagsterClient, DagsterError
from .execution import (  # noqa: F401 — re-exported for plugins/tests that imported them from here
    MAX_RETRY_DELAY_S,
    OL_NAMESPACE,
    OL_PRODUCER,
    RunExecution,
    StepContext,
    _Context,
    discover_pipelines,
)

log = logging.getLogger(__name__)


# Built-in pipelines that always run in the control plane, even when the full profile dispatches everything else to
# Dagster. They need the control plane's own database client, the notebook agent and the backup volume (ADR-0024):
# the Dagster code location has none of those (it would archive an empty notebook set, silently).
CONTROL_PLANE_PIPELINES = frozenset({"platform_backup"})


class PipelineRunner:
    def __init__(self) -> None:
        s = get_settings()
        self.executor = s.executor
        self.pipelines: dict[str, Pipeline] = {}
        self.execution = RunExecution(self.pipelines)
        self._pool = ThreadPoolExecutor(max_workers=s.max_concurrent_runs, thread_name_prefix="olh-run")
        self._active: set[str] = set()
        self._launch_failed: set[str] = set()
        self._lock = threading.Lock()
        self._dagster: DagsterClient | None = None
        self.last_reconcile_error: str | None = None

    # ------------------------------------------------------------------ setup
    def load(self) -> None:
        self.pipelines = discover_pipelines()
        self.execution.pipelines = self.pipelines
        log.info("pipelines available: %s (executor=%s)", sorted(self.pipelines), self.executor)

    @property
    def dagster(self) -> DagsterClient:
        if self._dagster is None:
            self._dagster = DagsterClient()
        return self._dagster

    def recover(self) -> int:
        """Handle runs left by a previous process. Queued runs are kept and re-dispatched.

        In-process runs that were ``running`` died with the process and are failed. With the Dagster
        executor, runs that Dagster launched are reconciled against Dagster's run status instead."""
        q = update(PipelineRun).where(PipelineRun.status == "running")
        if self.executor == "dagster":
            q = q.where(PipelineRun.external_run_id.is_(None))
        with session_scope() as db:
            res = db.execute(
                q.values(
                    status="failed",
                    finished_at=utcnow(),
                    error="Interrupted by platform restart; re-run to resume (runs are idempotent).",
                )
            )
            db.commit()
            failed = res.rowcount or 0
        if self.executor == "dagster":
            try:
                failed += self.reconcile()
            except DagsterError as e:
                log.warning("startup reconciliation with Dagster deferred: %s", e)
        return failed

    def stats(self) -> dict[str, int]:
        with session_scope() as db:
            running = len(db.scalars(select(PipelineRun.id).where(PipelineRun.status == "running")).all())
            queued = len(db.scalars(select(PipelineRun.id).where(PipelineRun.status == "queued")).all())
        return {"running": running, "queued": queued}

    # ------------------------------------------------------------------ submit / dispatch
    def submit(
        self,
        name: str,
        params: dict[str, Any] | None,
        user: str,
        *,
        trigger: str = "manual",
        max_retries: int = 0,
        retry_delay_s: int = 60,
        schedule_id: str | None = None,
        backfill_id: str | None = None,
        backfill_index: int | None = None,
        environment: str = "prod",
        db: Any = None,
    ) -> str:
        """Create a queued run and dispatch it. Pass ``db`` to create it inside a caller's transaction
        (the caller commits; dispatch then happens on the next scheduler tick)."""
        p = self.pipelines.get(name)
        if p is None:
            raise KeyError(name)
        resolved = p.resolve_params(params)
        get_settings().catalog_for(environment)  # ValueError for an unknown environment
        run = PipelineRun(
            pipeline=name,
            params=resolved,
            triggered_by=user,
            status="queued",
            trigger=trigger,
            max_retries=max_retries,
            retry_delay_s=retry_delay_s,
            schedule_id=schedule_id,
            backfill_id=backfill_id,
            backfill_index=backfill_index,
            executor=self.executor,
            environment=environment,
        )
        for i, st in enumerate(p.steps):
            run.steps.append(RunStep(position=i, name=st.name, status="pending"))
        if db is not None:
            db.add(run)
            db.flush()
            return run.id
        with session_scope() as s:
            s.add(run)
            s.commit()
            run_id = run.id
        self.dispatch(run_id)
        return run_id

    def dispatch(self, run_id: str) -> bool:
        """Hand a queued run to the executor unless it is already being handed over."""
        with self._lock:
            if run_id in self._active:
                return False
            self._active.add(run_id)
        if self.executor == "dagster" and not self._in_control_plane(run_id):
            try:
                return self._launch(run_id)
            finally:
                with self._lock:
                    self._active.discard(run_id)
        self._pool.submit(self._execute_guarded, run_id)
        return True

    @staticmethod
    def _in_control_plane(run_id: str) -> bool:
        """True when the run's pipeline must execute in this process (see CONTROL_PLANE_PIPELINES)."""
        with session_scope() as db:
            name = db.scalar(select(PipelineRun.pipeline).where(PipelineRun.id == run_id))
        return name in CONTROL_PLANE_PIPELINES

    def _launch(self, run_id: str) -> bool:
        """Launch the Dagster job for a queued run and remember Dagster's run id on it.

        A failed launch leaves the run queued with no external id; the next scheduler tick retries it."""
        with session_scope() as db:
            run = db.get(PipelineRun, run_id)
            if run is None or run.status != "queued" or run.external_run_id:
                return False
            pipeline, trigger, attempt = run.pipeline, run.trigger, run.attempt
        tags = {"olh/run_id": run_id, "olh/pipeline": pipeline, "olh/trigger": trigger, "olh/attempt": str(attempt)}
        try:
            ext = self.dagster.launch(pipeline, run_id, tags)
        except DagsterError as e:
            log.warning("Dagster launch of run %s failed (will retry): %s", run_id, e)
            if run_id not in self._launch_failed:
                self._launch_failed.add(run_id)
                self._run_log(run_id, f"Dagster launch failed; retrying on the next scheduler tick: {e}", "WARN")
            return False
        self._launch_failed.discard(run_id)
        with session_scope() as db:
            # The job's claim may already have recorded its id; never overwrite it.
            db.execute(
                update(PipelineRun)
                .where(PipelineRun.id == run_id, PipelineRun.external_run_id.is_(None))
                .values(external_run_id=ext, executor="dagster")
            )
            db.commit()
        self._run_log(run_id, f"Launched as Dagster run {ext}")
        return True

    @staticmethod
    def _run_log(run_id: str, message: str, level: str = "INFO") -> None:
        with session_scope() as db:
            db.add(RunLog(run_id=run_id, level=level, step=None, message=message))
            db.commit()

    def active(self) -> set[str]:
        with self._lock:
            return set(self._active)

    def dispatch_due(self) -> int:
        """Dispatch queued runs whose ``not_before`` has passed (retries, runs queued before a restart).
        With Dagster, runs already launched (they have an external id) are left to Dagster."""
        now = utcnow()
        q = (
            select(PipelineRun.id)
            .where(PipelineRun.status == "queued")
            .where((PipelineRun.not_before.is_(None)) | (PipelineRun.not_before <= now))
            .order_by(PipelineRun.created_at)
        )
        if self.executor == "dagster":
            q = q.where(PipelineRun.external_run_id.is_(None))
        with session_scope() as db:
            ids = db.scalars(q).all()
        return sum(1 for i in ids if i not in self.active() and self.dispatch(i))

    # ------------------------------------------------------------------ cancel / reconcile
    def cancel(self, run_id: str) -> bool:
        """Cancel a run that has not started yet (e.g. a pending retry). Running runs are not interrupted."""
        with session_scope() as db:
            res = db.execute(
                update(PipelineRun)
                .where(PipelineRun.id == run_id, PipelineRun.status == "queued")
                .values(status="cancelled", finished_at=utcnow(), error="Cancelled before start")
            )
            db.execute(
                update(RunStep).where(RunStep.run_id == run_id, RunStep.status == "pending").values(status="skipped")
            )
            db.commit()
            ext = db.scalar(select(PipelineRun.external_run_id).where(PipelineRun.id == run_id))
        if res.rowcount and ext and self.executor == "dagster":
            # Launched but not claimed yet: stop the Dagster run too (its claim would refuse anyway).
            try:
                self.dagster.terminate(ext)
            except DagsterError as e:
                log.warning("could not terminate Dagster run %s of cancelled run %s: %s", ext, run_id, e)
        return bool(res.rowcount)

    def reconcile(self) -> int:
        """Compare launched, unfinished runs with Dagster. Returns how many runs were failed.

        - Dagster finished (SUCCESS/FAILURE/CANCELED) but the run is still queued/running: the worker
          died before recording a result, or never claimed it. The run is failed (retry policy applies).
        - Dagster does not know the run: a queued run is re-launched; a running one is failed.
        - Anything else (QUEUED, STARTING, STARTED, CANCELING): still in progress, left alone.
        Raises :class:`DagsterError` when Dagster is unreachable (nothing is changed)."""
        if self.executor != "dagster":
            return 0
        with session_scope() as db:
            rows = db.execute(
                select(PipelineRun.id, PipelineRun.status, PipelineRun.external_run_id).where(
                    PipelineRun.status.in_(("queued", "running")), PipelineRun.external_run_id.is_not(None)
                )
            ).all()
        if not rows:
            self.last_reconcile_error = None
            return 0
        try:
            statuses = self.dagster.statuses([r.external_run_id for r in rows])
        except DagsterError as e:
            self.last_reconcile_error = str(e)
            raise
        self.last_reconcile_error = None
        failed = 0
        for run_id, status, ext in rows:
            ds = statuses.get(ext)
            if ds is None and status == "queued":
                with session_scope() as db:
                    db.execute(
                        update(PipelineRun)
                        .where(PipelineRun.id == run_id, PipelineRun.status == "queued")
                        .values(external_run_id=None)
                    )
                    db.commit()
                self._run_log(run_id, f"Dagster has no run {ext}; launching again", "WARN")
            elif ds is None or ds in TERMINAL:
                what = "is unknown to Dagster" if ds is None else f"ended with status {ds}"
                stage = "before starting" if status == "queued" else "without recording a result"
                err = f"Dagster run {ext} {what} {stage} (worker lost or run terminated)"
                changed, retry_id, note = self.execution.fail_and_maybe_retry(run_id, err, only_if_active=True)
                if changed:  # a no-op if the worker recorded a result meanwhile
                    failed += 1
                    self._run_log(run_id, f"Reconciled with Dagster: {err}", "ERROR")
                    if retry_id:
                        self._run_log(run_id, note, "WARN")
        return failed

    # ------------------------------------------------------------------ in-process execution
    def _execute_guarded(self, run_id: str) -> None:
        try:
            self.execution.execute(run_id, executor="inprocess")
        except Exception as e:  # noqa: BLE001 — never let a worker thread die silently
            log.exception("run %s crashed outside step handling", run_id)
            # Such as a catalog that refuses the platform before the first step. Without this the run stays "running".
            err = f"the run could not start or finish: {type(e).__name__}: {e}"[:2000]
            changed, retry_id, note = self.execution.fail_and_maybe_retry(run_id, err, only_if_active=True)
            if changed:
                self._run_log(run_id, err, "ERROR")
                if retry_id:
                    self._run_log(run_id, note, "WARN")
        finally:
            with self._lock:
                self._active.discard(run_id)


_runner: PipelineRunner | None = None


def runner() -> PipelineRunner:
    global _runner
    if _runner is None:
        _runner = PipelineRunner()
    return _runner
