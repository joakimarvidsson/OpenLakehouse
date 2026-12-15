"""Build one Dagster job per OpenLakehouse pipeline plugin (ADR-0017).

Job ``<pipeline>``::

    olh_claim ──> <step 1> ──> <step 2> ──> ... ──> olh_finish

- ``olh_claim`` takes the control-plane run id from the run config and claims the run with the same
  atomic ``queued → running`` update as the in-process executor. A run that is not queued
  (cancelled, already claimed, finished) is refused: the op raises and nothing executes.
- Each step op calls :meth:`RunExecution.run_step`, the same code the in-process executor uses, so
  step status, rows, snapshots, logs, quality results and lineage land in the control-plane database.
  A failing step records the failure (and any retry the run's policy allows) before failing the op.
- ``olh_finish`` marks the run succeeded.

Ops run sequentially in the run worker process (``in_process_executor``) and pass only a small dict
(``mem_io_manager``), so plugins are imported once per run and nothing is written to Dagster storage.

Tracing (ADR-0038): ``olh_claim`` opens the ``pipeline <name>`` span, each step op runs inside it (so its
``step <name>`` span is a child) and ``olh_finish`` or the failing step ends it, as the in-process executor does.
The span is kept in this process for the run's lifetime and flushed when it ends, since run workers are short-lived.
"""

# No `from __future__ import annotations`: Dagster inspects the op signatures at definition time.

import re
from typing import Any

from dagster import (
    Definitions,
    Failure,
    Field,
    In,
    JobDefinition,
    OpDefinition,
    OpExecutionContext,
    Out,
    in_process_executor,
    job,
    mem_io_manager,
    op,
)
from openlakehouse import tracing
from openlakehouse.pipelines.base import Pipeline, Step
from openlakehouse.pipelines.dagster_client import CLAIM_OP, job_name
from openlakehouse.pipelines.execution import ClaimedRun, RunExecution, StepFailed
from opentelemetry import trace
from opentelemetry.trace import Span

FINISH_OP = "olh_finish"

# Open ``pipeline <name>`` spans of the runs executing in this run worker, by control-plane run id.
_run_spans: dict[str, Span] = {}


def _open_run_span(run: ClaimedRun) -> None:
    _run_spans[run.run_id] = tracing.tracer().start_span(
        f"pipeline {run.pipeline}",
        attributes={
            f"olh.{k}": v
            for k, v in {
                "run_id": run.run_id,
                "pipeline": run.pipeline,
                "environment": run.environment,
                "executor": "dagster",
                "attempt": run.attempt,
            }.items()
            if v is not None
        },
    )


def _run_span(run_id: str) -> Span:
    return _run_spans.get(run_id) or trace.INVALID_SPAN


def _close_run_span(run_id: str, status: str, error: str | None = None, failed_step: str | None = None) -> None:
    sp = _run_spans.pop(run_id, None)
    if sp is None:
        return
    tracing.set_attrs(sp, status=status, failed_step=failed_step)
    if error:
        tracing.fail(sp, error)
    sp.end()
    tracing.flush()


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def make_claim_op(execution: RunExecution, pipelines_by_job: dict[str, str]) -> OpDefinition:
    @op(
        name=CLAIM_OP,
        config_schema={"run_id": Field(str, description="Control-plane run id (pipeline_runs.id)")},
        out=Out(dict),
        description="Claim the queued control-plane run (refuses runs that are not queued).",
    )
    def olh_claim(context: OpExecutionContext) -> dict[str, Any]:
        run_id = context.op_config["run_id"]
        run = execution.claim(run_id, executor="dagster", external_run_id=context.run_id)
        if run is None:
            raise Failure(
                description=(
                    f"Control-plane run {run_id} is not queued (cancelled, already claimed or finished); "
                    "refusing to execute it."
                )
            )
        expected = pipelines_by_job.get(context.job_name)
        if run.pipeline != expected:
            execution.fail_and_maybe_retry(
                run_id, f"Run belongs to pipeline {run.pipeline}, not job {context.job_name}"
            )
            raise Failure(description=f"Run {run_id} is a {run.pipeline} run, not {expected}")
        _open_run_span(run)
        if execution.begin(run, note=f" dagster_run={context.run_id}") is None:
            _close_run_span(run.run_id, "failed", "run could not start")
            raise Failure(description=f"Pipeline {run.pipeline} is not installed in this code location")
        context.log.info(f"claimed control-plane run {run_id} ({run.pipeline}, attempt {run.attempt})")
        return run.as_dict()

    return olh_claim


def make_finish_op(execution: RunExecution) -> OpDefinition:
    @op(name=FINISH_OP, ins={"run": In(dict)}, description="Mark the control-plane run succeeded.")
    def olh_finish(context: OpExecutionContext, run: dict[str, Any]) -> None:
        with trace.use_span(_run_span(run["run_id"]), end_on_exit=False):
            execution.succeed(execution.context(ClaimedRun.from_dict(run)))
        _close_run_span(run["run_id"], "succeeded")
        context.log.info(f"control-plane run {run['run_id']} succeeded")

    return olh_finish


def make_step_op(execution: RunExecution, pipeline: Pipeline, st: Step) -> OpDefinition:
    @op(
        # Op definition names are unique per code location; the node is aliased to the step name.
        name=f"{_safe(pipeline.name)}__{_safe(st.name)}",
        ins={"run": In(dict)},
        out=Out(dict),
        description=st.description,
        tags={"olh/pipeline": pipeline.name, "olh/step": st.name},
    )
    def step_op(context: OpExecutionContext, run: dict[str, Any]) -> dict[str, Any]:
        ctx = execution.context(ClaimedRun.from_dict(run))
        try:
            with trace.use_span(_run_span(run["run_id"]), end_on_exit=False):
                out = execution.run_step(ctx, st)
        except StepFailed as e:
            execution.fail(ctx, st.name, e.error)
            _close_run_span(run["run_id"], "failed", f"step {st.name} failed: {type(e.error).__name__}", st.name)
            raise Failure(description=f"{st.name}: {e.error}"[:2000]) from e.error
        context.log.info(f"{st.name}: rows_in={out.rows_in} rows_out={out.rows_out} snapshot={out.snapshot_id}")
        return run

    return step_op


def build_job(pipeline: Pipeline, execution: RunExecution, claim: OpDefinition, finish: OpDefinition) -> JobDefinition:
    steps = [(_safe(st.name), make_step_op(execution, pipeline, st)) for st in pipeline.steps]
    reserved = {CLAIM_OP, FINISH_OP}
    if any(alias in reserved for alias, _ in steps):
        raise ValueError(f"{pipeline.name}: step names {sorted(reserved)} are reserved")

    @job(
        name=job_name(pipeline.name),
        description=f"{pipeline.title}: {pipeline.description}",
        executor_def=in_process_executor,
        resource_defs={"io_manager": mem_io_manager},
        tags={"olh/pipeline": pipeline.name, "olh/domain": pipeline.domain},
    )
    def _job() -> None:
        r = claim()
        for alias, step_op in steps:
            r = step_op.alias(alias)(r)
        finish(r)

    return _job


def build_definitions(pipelines: dict[str, Pipeline], execution: RunExecution | None = None) -> Definitions:
    """Definitions with one job per pipeline. ``execution`` defaults to one over ``pipelines``."""
    execution = execution or RunExecution(pipelines)
    by_job = {job_name(p.name): p.name for p in pipelines.values()}
    claim, finish = make_claim_op(execution, by_job), make_finish_op(execution)
    return Definitions(jobs=[build_job(p, execution, claim, finish) for p in pipelines.values()])
