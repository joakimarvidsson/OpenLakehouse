"""Dagster job builder: real Dagster runs (``execute_in_process``) of stub pipelines writing to a
SQLite control-plane database through the shared step loop."""

from __future__ import annotations

import pytest
from dagster import DagsterInstance
from openlakehouse.pipelines.base import Pipeline, Step, StepOutcome
from openlakehouse.pipelines.dagster_client import job_name, run_config
from openlakehouse.pipelines.execution import RunExecution
from sqlalchemy import select

CALLS: list[str] = []


def _step(name: str, fail: bool = False):
    def fn(ctx):
        CALLS.append(f"{ctx.run_id}:{name}")
        if fail:
            raise RuntimeError(f"{name} exploded")
        ctx.lineage([f"brz_t.{name}_in"], [f"slv_t.{name}_out"])
        return StepOutcome(rows_in=10, rows_out=9)

    return fn


GOOD = Pipeline(
    "stub_good", "Stub", "ok", "test", [Step("extract", "e", _step("extract")), Step("load", "l", _step("load"))]
)
BAD = Pipeline(
    "stub-bad",  # not a valid Dagster name: must be sanitised
    "Stub bad",
    "fails",
    "test",
    [
        Step("extract", "e", _step("extract")),
        Step("load", "l", _step("load", fail=True)),
        Step("publish", "p", _step("publish")),
    ],
)
PIPELINES = {GOOD.name: GOOD, BAD.name: BAD}


@pytest.fixture
def defs(control_db):
    from openlakehouse_dagster.jobs import build_definitions

    CALLS.clear()
    return build_definitions(PIPELINES, RunExecution(PIPELINES))


@pytest.fixture
def instance():
    with DagsterInstance.ephemeral() as inst:
        yield inst


def _queued(name: str, **kw) -> str:
    from openlakehouse.pipelines.runner import PipelineRunner

    r = PipelineRunner()
    r.pipelines = PIPELINES
    from openlakehouse.db import session_scope

    with session_scope() as db:
        run_id = r.submit(name, {}, "tester", db=db, **kw)
        db.commit()
    return run_id


def _run(db, run_id):
    with db.session_scope() as s:
        r = s.get(db.PipelineRun, run_id)
        return r, [(st.name, st.status) for st in r.steps]


def test_one_job_per_pipeline_with_steps_in_order(defs):
    jobs = {j.name: j for j in defs.resolve_all_job_defs()}
    assert set(jobs) == {"stub_good", "stub_bad"} == {job_name(p) for p in PIPELINES}
    g = jobs["stub_bad"].graph
    upstream = {
        n.name: [
            o.node_name
            for outs in g.dependency_structure.input_to_upstream_outputs_for_node(n.name).values()
            for o in outs
        ]
        for n in g.nodes
    }
    order, node = [], "olh_claim"
    while node:
        order.append(node)
        node = next((k for k, v in upstream.items() if v == [node]), None)
    assert order == ["olh_claim", "extract", "load", "publish", "olh_finish"]


def test_job_executes_run_and_records_dagster_run_id(defs, instance, control_db):
    run_id = _queued("stub_good")
    job = defs.resolve_job_def("stub_good")
    res = job.execute_in_process(run_config=run_config(run_id), instance=instance, tags={"olh/run_id": run_id})
    assert res.success
    run, steps = _run(control_db, run_id)
    assert run.status == "succeeded" and run.executor == "dagster" and run.external_run_id == res.run_id
    assert steps == [("extract", "succeeded"), ("load", "succeeded")]
    assert CALLS == [f"{run_id}:extract", f"{run_id}:load"]
    with control_db.session_scope() as s:
        assert s.get(control_db.RunStep, 1).rows_out == 9
        logs = [x.message for x in s.scalars(select(control_db.RunLog).where(control_db.RunLog.run_id == run_id))]
        edges = s.scalars(select(control_db.LineageEdge).where(control_db.LineageEdge.run_id == run_id)).all()
    assert logs[0].endswith(f"dagster_run={res.run_id}") and logs[-1] == "Run succeeded"
    assert {(e.step, e.target) for e in edges} == {("extract", "slv_t.extract_out"), ("load", "slv_t.load_out")}
    assert instance.get_run_by_id(res.run_id).is_success


def test_failing_step_fails_run_skips_rest_and_queues_retry(defs, instance, control_db):
    run_id = _queued("stub-bad", max_retries=1, retry_delay_s=10)
    res = defs.resolve_job_def("stub_bad").execute_in_process(
        run_config=run_config(run_id), instance=instance, raise_on_error=False
    )
    assert not res.success
    assert {e.step_key for e in res.get_step_failure_events()} == {"load"}
    assert "publish" in {e.step_key for e in res.get_step_skipped_events()} or not res.is_node_success("publish")
    run, steps = _run(control_db, run_id)
    assert run.status == "failed" and run.error.startswith("load: load exploded")
    assert steps == [("extract", "succeeded"), ("load", "failed"), ("publish", "skipped")]
    assert CALLS == [f"{run_id}:extract", f"{run_id}:load"]
    with control_db.session_scope() as s:
        retry = s.scalar(select(control_db.PipelineRun).where(control_db.PipelineRun.retry_of == run_id))
    assert retry.status == "queued" and retry.attempt == 2 and retry.trigger == "retry"


def test_job_refuses_runs_that_are_not_queued(defs, instance, control_db):
    from openlakehouse.pipelines.runner import PipelineRunner

    run_id = _queued("stub_good")
    job = defs.resolve_job_def("stub_good")
    assert job.execute_in_process(run_config=run_config(run_id), instance=instance).success
    CALLS.clear()
    # Same run again (e.g. a duplicate launch): refused, nothing executes or changes.
    again = job.execute_in_process(run_config=run_config(run_id), instance=instance, raise_on_error=False)
    assert not again.success and CALLS == []
    failure = again.get_step_failure_events()[0]
    assert failure.step_key == "olh_claim" and "not queued" in str(failure.event_specific_data.error)
    assert _run(control_db, run_id)[0].external_run_id != again.run_id

    cancelled = _queued("stub_good")
    r = PipelineRunner()
    r.pipelines = PIPELINES
    assert r.cancel(cancelled)
    res = job.execute_in_process(run_config=run_config(cancelled), instance=instance, raise_on_error=False)
    assert not res.success and CALLS == [] and _run(control_db, cancelled)[0].status == "cancelled"


def test_job_rejects_run_of_another_pipeline(defs, instance, control_db):
    run_id = _queued("stub_good")
    res = defs.resolve_job_def("stub_bad").execute_in_process(
        run_config=run_config(run_id), instance=instance, raise_on_error=False
    )
    assert not res.success and CALLS == []
    assert _run(control_db, run_id)[0].status == "failed"


def test_code_location_discovers_installed_plugins():
    from openlakehouse_dagster.definitions import defs

    jobs = {j.name: j for j in defs.resolve_all_job_defs()}
    assert {"markets_medallion", "ingest_sql", "ingest_rest", "ingest_file"} <= set(jobs)
    nodes = {n.name for n in jobs["markets_medallion"].graph.nodes}
    assert nodes == {"olh_claim", "ingest_bronze", "refine_silver", "build_gold", "olh_finish"}


@pytest.fixture
def spans():
    """Capture spans (ADR-0038)."""
    from openlakehouse import tracing
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    assert tracing.configure(exporter=exporter)
    return exporter


def _run_spans(exporter, run_id):
    return [s for s in exporter.get_finished_spans() if s.attributes.get("olh.run_id") == run_id]


def test_dagster_run_is_one_trace_with_step_children(defs, instance, control_db, spans):
    run_id = _queued("stub_good")
    job = defs.resolve_job_def("stub_good")
    assert job.execute_in_process(run_config=run_config(run_id), instance=instance).success
    got = _run_spans(spans, run_id)
    root = next(s for s in got if s.name == "pipeline stub_good")
    assert root.attributes["olh.executor"] == "dagster" and root.attributes["olh.status"] == "succeeded"
    steps = [s for s in got if s.name.startswith("step ")]
    assert [s.name for s in steps] == ["step extract", "step load"]
    assert all(s.context.trace_id == root.context.trace_id and s.parent.span_id == root.context.span_id for s in steps)


def test_dagster_failed_run_marks_its_span_failed(defs, instance, control_db, spans):
    from opentelemetry.trace import StatusCode

    run_id = _queued("stub-bad")
    defs.resolve_job_def("stub_bad").execute_in_process(
        run_config=run_config(run_id), instance=instance, raise_on_error=False
    )
    root = next(s for s in _run_spans(spans, run_id) if s.name == "pipeline stub-bad")
    assert root.attributes["olh.status"] == "failed" and root.attributes["olh.failed_step"] == "load"
    assert root.status.status_code == StatusCode.ERROR
