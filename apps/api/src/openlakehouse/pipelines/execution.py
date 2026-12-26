"""Step execution shared by every execution backend (ADR-0013, ADR-0017).

:class:`RunExecution` owns the bookkeeping of one control-plane run: the atomic claim of a queued
run, per-step status/rows/snapshot/log records, success, and failure with the retry policy. The
in-process executor (lite) calls :meth:`RunExecution.execute`; the Dagster job (full profile,
``packages/orchestration-dagster``) calls the same :meth:`claim`, :meth:`begin`, :meth:`run_step`,
:meth:`succeed` and :meth:`fail` from its ops. Both write to the control-plane database, which stays
the run of record.

This module must not import Dagster or start threads: the Dagster code location imports it.
"""

from __future__ import annotations

import logging
import traceback
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
from typing import Any

import pyarrow as pa
from sqlalchemy import select, update

from .. import tracing
from ..config import get_settings, scoped_ident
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
from . import openlineage
from .base import Pipeline, Step, StepOutcome

MAX_RETRY_DELAY_S = 3600
ACTIVE = ("queued", "running")

log = logging.getLogger(__name__)

OL_NAMESPACE = "openlakehouse"
OL_PRODUCER = "https://github.com/openlakehouse/openlakehouse"
OL_SCHEMA = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
OL_PARENT_SCHEMA = "https://openlineage.io/spec/facets/1-0-1/ParentRunFacet.json#/$defs/ParentRunFacet"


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


def step_run_uuid(run_id: str, step: str) -> str:
    """Deterministic OpenLineage run id of one step (job ``<pipeline>.<step>``) of a pipeline run."""
    return str(uuid.uuid5(uuid.UUID(hex=run_id), step))


class StepContext:
    """The :class:`~openlakehouse.pipelines.base.StepContext` implementation given to plugin steps."""

    def __init__(self, run_id: str, pipeline: str, params: dict[str, Any], environment: str = "prod") -> None:
        from ..lakehouse.catalog import get_catalog

        self.run_id = run_id
        self.pipeline = pipeline
        self.params = params
        self.environment = environment
        self.catalog = get_catalog("write", environment)
        self.current_step: str | None = None

    def sql(self, query: str) -> pa.Table:
        from ..lakehouse.query import query_service

        cur = query_service().cursor("write", self.environment)
        try:
            return cur.sql(query).to_arrow_table()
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
        limit = QualityResult.__table__.c.check.type.length
        with session_scope() as db:
            db.add(
                QualityResult(
                    run_id=self.run_id,
                    table_ident=scoped_ident(self.environment, table),
                    # A contract with a long list of allowed values has a long name. The log has all of it.
                    check=check if len(check) <= limit else check[: limit - 1] + "…",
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
                            source=scoped_ident(self.environment, src),
                            target=scoped_ident(self.environment, tgt),
                            pipeline=self.pipeline,
                            step=self.current_step or "",
                            run_id=self.run_id,
                        )
                    )
            db.commit()
        self._openlineage("COMPLETE", sources, targets)

    def openlineage_event(self, event_type: str, inputs: list[str], outputs: list[str]) -> dict[str, Any]:
        """An OpenLineage 2-0-2 RunEvent for the current step, with the pipeline run as parent."""
        s = get_settings()
        ns = f"polaris://{s.catalog_for(self.environment)}"
        step = self.current_step or ""
        return {
            "eventType": event_type,
            "eventTime": datetime.now(UTC).isoformat(),
            "producer": OL_PRODUCER,
            "schemaURL": OL_SCHEMA,
            "run": {
                "runId": step_run_uuid(self.run_id, step),
                "facets": {
                    "parent": {
                        "_producer": OL_PRODUCER,
                        "_schemaURL": OL_PARENT_SCHEMA,
                        "run": {"runId": str(uuid.UUID(hex=self.run_id))},
                        "job": {"namespace": OL_NAMESPACE, "name": self.pipeline},
                    }
                },
            },
            "job": {"namespace": OL_NAMESPACE, "name": f"{self.pipeline}.{step}"},
            "inputs": [{"namespace": ns if "." in i else "source", "name": i} for i in inputs],
            "outputs": [{"namespace": ns, "name": o} for o in outputs],
        }

    def _openlineage(self, event_type: str, inputs: list[str], outputs: list[str]) -> None:
        """Store the event and, when ``OLH_OPENLINEAGE_URL`` is set, export it (never fails the run)."""
        payload = self.openlineage_event(event_type, inputs, outputs)
        with session_scope() as db:
            db.add(OpenLineageEvent(run_id=self.run_id, event_type=event_type, payload=payload))
            db.commit()
        err = openlineage.emit(payload)
        if err:
            log.warning("OpenLineage export failed for run %s: %s", self.run_id, err)
            self.log(f"OpenLineage export to {get_settings().openlineage_url} failed (run continues): {err}", "WARN")


# Backwards-compatible name used before ADR-0017.
_Context = StepContext


@dataclass(frozen=True)
class ClaimedRun:
    run_id: str
    pipeline: str
    params: dict[str, Any]
    attempt: int
    environment: str = "prod"

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "pipeline": self.pipeline,
            "params": self.params,
            "attempt": self.attempt,
            "environment": self.environment,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ClaimedRun:
        return cls(d["run_id"], d["pipeline"], dict(d["params"]), int(d["attempt"]), d.get("environment", "prod"))


class StepFailed(RuntimeError):
    """A plugin step raised; the original exception is ``__cause__``."""

    def __init__(self, step: str, error: BaseException) -> None:
        super().__init__(f"{step}: {error}")
        self.step = step
        self.error = error


class RunExecution:
    """Executes control-plane runs step by step. Stateless apart from the installed pipelines."""

    def __init__(self, pipelines: dict[str, Pipeline]) -> None:
        self.pipelines = pipelines

    # ------------------------------------------------------------------ bookkeeping helpers
    @staticmethod
    def _set_run(run_id: str, **values: Any) -> None:
        with session_scope() as db:
            db.execute(update(PipelineRun).where(PipelineRun.id == run_id).values(**values))
            db.commit()

    @staticmethod
    def _set_step(run_id: str, name: str, **values: Any) -> None:
        with session_scope() as db:
            db.execute(update(RunStep).where(RunStep.run_id == run_id, RunStep.name == name).values(**values))
            db.commit()

    # ------------------------------------------------------------------ lifecycle
    def claim(
        self, run_id: str, *, executor: str = "inprocess", external_run_id: str | None = None
    ) -> ClaimedRun | None:
        """Atomically move a ``queued`` run to ``running``. Returns ``None`` (and changes nothing) when the
        run is not queued: cancelled, already claimed by another worker, or finished."""
        values: dict[str, Any] = {"status": "running", "started_at": utcnow(), "executor": executor}
        if external_run_id is not None:
            values["external_run_id"] = external_run_id
        with session_scope() as db:
            claimed = db.execute(
                update(PipelineRun).where(PipelineRun.id == run_id, PipelineRun.status == "queued").values(**values)
            ).rowcount
            db.commit()
            if not claimed:
                return None
            run = db.get(PipelineRun, run_id)
            assert run is not None
            return ClaimedRun(run.id, run.pipeline, dict(run.params), run.attempt, run.environment or "prod")

    def context(self, run: ClaimedRun) -> StepContext:
        return StepContext(run.run_id, run.pipeline, run.params, run.environment)

    def begin(self, run: ClaimedRun, ctx: StepContext | None = None, note: str = "") -> StepContext | None:
        """Log the start. Returns ``None`` (after failing the run) when the pipeline is not installed."""
        ctx = ctx or self.context(run)
        if run.pipeline not in self.pipelines:
            ctx.log(f"Pipeline {run.pipeline} is no longer installed", "ERROR")
            self._set_run(run.run_id, status="failed", finished_at=utcnow(), error=f"Unknown pipeline {run.pipeline}")
            return None
        ctx.log(f"Run started: pipeline={run.pipeline} attempt={run.attempt} params={run.params}{note}")
        return ctx

    def run_step(self, ctx: StepContext, st: Step) -> StepOutcome:
        """Run one plugin step with its bookkeeping. Raises :class:`StepFailed` if the step raises."""
        ctx.current_step = st.name
        self._set_step(ctx.run_id, st.name, status="running", started_at=utcnow())
        ctx.log(f"Step started: {st.name}")
        with tracing.span(f"step {st.name}", run_id=ctx.run_id, step=st.name) as sp:
            try:
                out = st.fn(ctx) or StepOutcome()
            except Exception as e:
                self._set_step(ctx.run_id, st.name, status="failed", finished_at=utcnow(), message=str(e)[:2000])
                tracing.fail(sp, type(e).__name__)
                raise StepFailed(st.name, e) from e
            tracing.set_attrs(sp, rows_in=out.rows_in, rows_out=out.rows_out)
        self._set_step(
            ctx.run_id,
            st.name,
            status="succeeded",
            finished_at=utcnow(),
            rows_in=out.rows_in,
            rows_out=out.rows_out,
            snapshot_id=str(out.snapshot_id) if out.snapshot_id is not None else None,
            message=out.message,
        )
        ctx.log(f"Step succeeded: {st.name} rows_in={out.rows_in} rows_out={out.rows_out} snapshot={out.snapshot_id}")
        return out

    def succeed(self, ctx: StepContext) -> None:
        ctx.current_step = None
        self._set_run(ctx.run_id, status="succeeded", finished_at=utcnow())
        ctx.log("Run succeeded")

    def fail(self, ctx: StepContext, failed_step: str | None, error: BaseException) -> str | None:
        """Record a failure: log, skip pending steps, fail the run and queue a retry if the policy allows.
        Returns the id of the queued retry, if any."""
        ctx.log(f"Run failed in step {failed_step}: {error}\n{traceback.format_exc()}", "ERROR")
        with session_scope() as db:
            db.execute(
                update(RunStep)
                .where(RunStep.run_id == ctx.run_id, RunStep.status == "pending")
                .values(status="skipped")
            )
            db.commit()
        _, retry_id, note = self.fail_and_maybe_retry(ctx.run_id, f"{failed_step}: {error}"[:4000])
        if retry_id:
            ctx.current_step = None
            ctx.log(note, "WARN")
        return retry_id

    def fail_and_maybe_retry(
        self, run_id: str, error: str, *, only_if_active: bool = False
    ) -> tuple[bool, str | None, str]:
        """Mark the run failed and, in the same transaction, queue the next attempt if retries remain.
        Returns ``(changed, retry_run_id, note)``.

        With ``only_if_active`` the run is changed only while it is still queued/running (used by
        reconciliation, which must not overwrite a result the worker recorded meanwhile)."""
        retry_id: str | None = None
        note = ""
        with session_scope() as db:
            q = select(PipelineRun).where(PipelineRun.id == run_id)
            if only_if_active:
                q = q.where(PipelineRun.status.in_(ACTIVE)).with_for_update()
            run = db.scalars(q).one_or_none()
            if run is None:
                return False, None, ""
            run.status, run.finished_at, run.error = "failed", utcnow(), error
            if only_if_active:
                for st in run.steps:
                    if st.status in ("pending", "running"):
                        st.status = "skipped" if st.status == "pending" else "failed"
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
                    environment=run.environment or "prod",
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
        return True, retry_id, note

    def execute(self, run_id: str, *, executor: str = "inprocess", external_run_id: str | None = None) -> str | None:
        """Claim and run a queued run end to end. Returns the final status, or ``None`` if not claimed."""
        run = self.claim(run_id, executor=executor, external_run_id=external_run_id)
        if run is None:
            return None
        with tracing.span(
            f"pipeline {run.pipeline}",
            run_id=run.run_id,
            pipeline=run.pipeline,
            environment=run.environment,
            executor=executor,
            attempt=run.attempt,
        ) as sp:
            ctx = self.begin(run)
            if ctx is None:
                tracing.set_attrs(sp, status="failed")
                tracing.fail(sp, "run could not start")
                return "failed"
            failed_step: str | None = None
            try:
                for st in self.pipelines[run.pipeline].steps:
                    failed_step = st.name
                    self.run_step(ctx, st)
                failed_step = None
                self.succeed(ctx)
                tracing.set_attrs(sp, status="succeeded")
                return "succeeded"
            except Exception as e:  # noqa: BLE001 — record any failure on the run
                err = e.error if isinstance(e, StepFailed) else e
                self.fail(ctx, failed_step, err)
                tracing.set_attrs(sp, status="failed", failed_step=failed_step)
                tracing.fail(sp, f"step {failed_step} failed: {type(err).__name__}")
                return "failed"
