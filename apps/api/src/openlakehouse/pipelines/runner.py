"""In-process pipeline executor (lite profile).

Runs are persisted in Postgres (status, steps, logs, quality, lineage) so history survives
restarts. Runs left ``running``/``queued`` by a crash are marked failed at startup.
The full profile will delegate execution to Dagster (see ADR-0007); this executor stays as the
dependency-free option for the lite profile.
"""

from __future__ import annotations

import logging
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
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
        """Fail runs orphaned by a previous crash/restart."""
        with session_scope() as db:
            res = db.execute(
                update(PipelineRun)
                .where(PipelineRun.status.in_(["queued", "running"]))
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

    def submit(self, name: str, params: dict[str, Any] | None, user: str) -> str:
        p = self.pipelines.get(name)
        if p is None:
            raise KeyError(name)
        resolved = p.resolve_params(params)
        with session_scope() as db:
            run = PipelineRun(pipeline=name, params=resolved, triggered_by=user, status="queued")
            for i, st in enumerate(p.steps):
                run.steps.append(RunStep(position=i, name=st.name, status="pending"))
            db.add(run)
            db.commit()
            run_id = run.id
        self._pool.submit(self._execute, run_id)
        return run_id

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
            run = db.get(PipelineRun, run_id)
            assert run is not None
            name, params = run.pipeline, dict(run.params)
        p = self.pipelines[name]
        self._set_run(run_id, status="running", started_at=utcnow())
        ctx = _Context(run_id, name, params)
        ctx.log(f"Run started: pipeline={name} params={params}")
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
            self._set_run(run_id, status="failed", finished_at=utcnow(), error=f"{failed_step}: {e}"[:4000])


_runner: PipelineRunner | None = None


def runner() -> PipelineRunner:
    global _runner
    if _runner is None:
        _runner = PipelineRunner()
    return _runner
