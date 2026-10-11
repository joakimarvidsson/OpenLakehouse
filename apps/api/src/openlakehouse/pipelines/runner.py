"""In-process pipeline executor (lite profile).

Runs are persisted in Postgres (status, steps, logs, quality, lineage) so history survives
restarts. Runs left ``running``/``queued`` by a crash are marked failed at startup.
The full profile will delegate execution to Dagster (see ADR-0007); this executor stays as the
dependency-free option for the lite profile.

Retries are new runs linked by ``retry_of`` (the first run of the chain) with ``attempt`` counting
up, delayed by ``not_before`` with exponential back-off. Delayed and restart-surviving queued runs
are dispatched by the scheduler loop (``scheduler.py``). One API process per deployment is assumed:
dispatch is de-duplicated in-process.
"""

from __future__ import annotations

import logging
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
from typing import Any

import pyarrow as pa
from sqlalchemy import select, update

from ..config import get_settings
from ..db import (
    LineageEdge,
    OpenLineageEvent,
    PipelineRun,
    QualityResult,
    RunLog,
    RunStep,
    session_scope,
    utcnow,
)
from ..lakehouse.catalog import get_catalog
from ..lakehouse.query import query_service
from .base import Pipeline, StepOutcome

MAX_RETRY_DELAY_S = 3600

log = logging.getLogger(__name__)

OL_NAMESPACE = "openlakehouse"
OL_PRODUCER = "https://github.com/openlakehouse/openlakehouse"


def discover_pipelines() -> dict[str, Pipeline]:
    found: dict[str, Pipeline] = {}
    for ep in entry_points(group="openlakehouse.pipelines"):
        try:
            p = ep.load()
            p = p() if callable(p) and not isinstance(p, Pipeline) else p
            found[p.name] = p
        except Exception:  # noqa: BLE001 — a broken plugin must not take the platform down
            log.exception("failed to load pipeline plugin %s", ep.name)
    return found


class _Context:
    def __init__(self, run_id: str, pipeline: str, params: dict[str, Any]) -> None:
        self.run_id = run_id
        self.pipeline = pipeline
        self.params = params
        self.catalog = get_catalog("write")
        self.current_step: str | None = None

    def sql(self, query: str) -> pa.Table:
        cur = query_service().cursor("write")
        try:
            return cur.execute(query).to_arrow_table()
        finally:
            cur.close()

    def log(self, message: str, level: str = "INFO") -> None:
        with session_scope() as db:
            db.add(RunLog(run_id=self.run_id, level=level, step=self.current_step, message=message))
            db.commit()

    def quality(
        self, table: str, check: str, passed: bool, observed: Any = None, expected: Any = None, warn_only: bool = False
    ) -> bool:
        status = "passed" if passed else ("warning" if warn_only else "failed")
        with session_scope() as db:
            db.add(
                QualityResult(
                    run_id=self.run_id,
                    table_ident=table,
                    check=check,
                    status=status,
                    observed=None if observed is None else str(observed),
                    expected=None if expected is None else str(expected),
                )
            )
            db.commit()
        self.log(
            f"DQ {status.upper()}: {table}: {check} (observed={observed}, expected={expected})",
            "INFO" if passed else ("WARN" if warn_only else "ERROR"),
        )
        return passed

    def lineage(self, sources: list[str], targets: list[str]) -> None:
        with session_scope() as db:
            for src in sources:
                for tgt in targets:
                    db.add(
                        LineageEdge(
                            source=src,
                            target=tgt,
                            pipeline=self.pipeline,
                            step=self.current_step or "",
                            run_id=self.run_id,
                        )
                    )
            db.commit()
        self._openlineage("COMPLETE", sources, targets)

    def _openlineage(self, event_type: str, inputs: list[str], outputs: list[str]) -> None:
        """Store an OpenLineage 2-0-2 RunEvent for this step."""
        s = get_settings()
        ns = f"polaris://{s.catalog}"
        payload = {
            "eventType": event_type,
            "eventTime": datetime.now(UTC).isoformat(),
            "producer": OL_PRODUCER,
            "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent",
            "run": {"runId": str(uuid.UUID(hex=self.run_id))},
            "job": {"namespace": OL_NAMESPACE, "name": f"{self.pipeline}.{self.current_step}"},
            "inputs": [{"namespace": ns if "." in i else "source", "name": i} for i in inputs],
            "outputs": [{"namespace": ns, "name": o} for o in outputs],
        }
        with session_scope() as db:
            db.add(OpenLineageEvent(run_id=self.run_id, event_type=event_type, payload=payload))
            db.commit()


class PipelineRunner:
    def __init__(self) -> None:
        self.pipelines: dict[str, Pipeline] = {}
        self._pool = ThreadPoolExecutor(max_workers=get_settings().max_concurrent_runs, thread_name_prefix="olh-run")
        self._active: set[str] = set()
        self._lock = threading.Lock()

    def load(self) -> None:
        self.pipelines = discover_pipelines()
        log.info("pipelines available: %s", sorted(self.pipelines))

    def recover(self) -> int:
        """Fail runs orphaned by a previous crash/restart. Queued runs are kept and re-dispatched."""
        with session_scope() as db:
            res = db.execute(
                update(PipelineRun)
                .where(PipelineRun.status == "running")
                .values(
                    status="failed",
                    finished_at=utcnow(),
                    error="Interrupted by platform restart; re-run to resume (runs are idempotent).",
                )
            )
            db.commit()
            return res.rowcount or 0

    def stats(self) -> dict[str, int]:
        with session_scope() as db:
            running = len(db.scalars(select(PipelineRun.id).where(PipelineRun.status == "running")).all())
            queued = len(db.scalars(select(PipelineRun.id).where(PipelineRun.status == "queued")).all())
        return {"running": running, "queued": queued}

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
        db: Any = None,
    ) -> str:
        """Create a queued run and dispatch it. Pass ``db`` to create it inside a caller's transaction
        (the caller commits; dispatch then happens on the next scheduler tick)."""
        p = self.pipelines.get(name)
        if p is None:
            raise KeyError(name)
        resolved = p.resolve_params(params)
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
        """Hand a queued run to the worker pool unless it is already there."""
        with self._lock:
            if run_id in self._active:
                return False
            self._active.add(run_id)
        self._pool.submit(self._execute_guarded, run_id)
        return True

    def active(self) -> set[str]:
        with self._lock:
            return set(self._active)

    def dispatch_due(self) -> int:
        """Dispatch queued runs whose ``not_before`` has passed (retries, runs queued before a restart)."""
        now = utcnow()
        with session_scope() as db:
            ids = db.scalars(
                select(PipelineRun.id)
                .where(PipelineRun.status == "queued")
                .where((PipelineRun.not_before.is_(None)) | (PipelineRun.not_before <= now))
                .order_by(PipelineRun.created_at)
            ).all()
        return sum(1 for i in ids if i not in self.active() and self.dispatch(i))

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
            return bool(res.rowcount)

    def _execute_guarded(self, run_id: str) -> None:
        try:
            self._execute(run_id)
        except Exception:  # noqa: BLE001 — never let a worker thread die silently
            log.exception("run %s crashed outside step handling", run_id)
        finally:
            with self._lock:
                self._active.discard(run_id)

    def _set_run(self, run_id: str, **values: Any) -> None:
        with session_scope() as db:
            db.execute(update(PipelineRun).where(PipelineRun.id == run_id).values(**values))
            db.commit()

    def _set_step(self, run_id: str, name: str, **values: Any) -> None:
        with session_scope() as db:
            db.execute(update(RunStep).where(RunStep.run_id == run_id, RunStep.name == name).values(**values))
            db.commit()

    def _execute(self, run_id: str) -> None:
        with session_scope() as db:
            # Claim the run atomically: a cancelled or already-started run is left alone.
            claimed = db.execute(
                update(PipelineRun)
                .where(PipelineRun.id == run_id, PipelineRun.status == "queued")
                .values(status="running", started_at=utcnow())
            ).rowcount
            db.commit()
            if not claimed:
                return
            run = db.get(PipelineRun, run_id)
            assert run is not None
            name, params, attempt = run.pipeline, dict(run.params), run.attempt
        p = self.pipelines.get(name)
        ctx = _Context(run_id, name, params)
        if p is None:
            ctx.log(f"Pipeline {name} is no longer installed", "ERROR")
            self._set_run(run_id, status="failed", finished_at=utcnow(), error=f"Unknown pipeline {name}")
            return
        ctx.log(f"Run started: pipeline={name} attempt={attempt} params={params}")
        failed_step: str | None = None
        try:
            for st in p.steps:
                ctx.current_step = st.name
                self._set_step(run_id, st.name, status="running", started_at=utcnow())
                ctx.log(f"Step started: {st.name}")
                try:
                    out = st.fn(ctx) or StepOutcome()
                except Exception as e:
                    failed_step = st.name
                    self._set_step(run_id, st.name, status="failed", finished_at=utcnow(), message=str(e)[:2000])
                    raise
                self._set_step(
                    run_id,
                    st.name,
                    status="succeeded",
                    finished_at=utcnow(),
                    rows_in=out.rows_in,
                    rows_out=out.rows_out,
                    snapshot_id=str(out.snapshot_id) if out.snapshot_id is not None else None,
                    message=out.message,
                )
                ctx.log(
                    f"Step succeeded: {st.name} rows_in={out.rows_in} rows_out={out.rows_out} "
                    f"snapshot={out.snapshot_id}"
                )
            ctx.current_step = None
            self._set_run(run_id, status="succeeded", finished_at=utcnow())
            ctx.log("Run succeeded")
        except Exception as e:  # noqa: BLE001 — record any failure on the run
            ctx.log(f"Run failed in step {failed_step}: {e}\n{traceback.format_exc()}", "ERROR")
            with session_scope() as db:
                db.execute(
                    update(RunStep)
                    .where(RunStep.run_id == run_id, RunStep.status == "pending")
                    .values(status="skipped")
                )
                db.commit()
            self._fail_and_maybe_retry(run_id, f"{failed_step}: {e}"[:4000], ctx)

    def _fail_and_maybe_retry(self, run_id: str, error: str, ctx: _Context) -> None:
        """Mark the run failed and, in the same transaction, queue the next attempt if retries remain."""
        retry_id: str | None = None
        with session_scope() as db:
            run = db.get(PipelineRun, run_id)
            assert run is not None
            run.status, run.finished_at, run.error = "failed", utcnow(), error
            if run.attempt <= run.max_retries and run.pipeline in self.pipelines:
                delay = min(run.retry_delay_s * 2 ** (run.attempt - 1), MAX_RETRY_DELAY_S)
                nxt = PipelineRun(
                    pipeline=run.pipeline,
                    params=dict(run.params),
                    triggered_by=run.triggered_by,
                    status="queued",
                    trigger="retry",
                    attempt=run.attempt + 1,
                    max_retries=run.max_retries,
                    retry_delay_s=run.retry_delay_s,
                    retry_of=run.retry_of or run.id,
                    not_before=utcnow() + timedelta(seconds=delay),
                    schedule_id=run.schedule_id,
                    backfill_id=run.backfill_id,
                    backfill_index=run.backfill_index,
                )
                for i, st in enumerate(self.pipelines[run.pipeline].steps):
                    nxt.steps.append(RunStep(position=i, name=st.name, status="pending"))
                db.add(nxt)
                db.flush()
                retry_id = nxt.id
                note = (
                    f"Retry scheduled in {delay}s: run {retry_id} (attempt {run.attempt + 1} of {run.max_retries + 1})"
                )
            db.commit()
        if retry_id:
            ctx.current_step = None
            ctx.log(note, "WARN")


_runner: PipelineRunner | None = None


def runner() -> PipelineRunner:
    global _runner
    if _runner is None:
        _runner = PipelineRunner()
    return _runner
