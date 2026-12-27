"""The shared step loop (RunExecution) and Dagster-mode dispatch/reconciliation of PipelineRunner.

Runs against a real (SQLite) control-plane schema; no Polaris/S3/Dagster needed."""

from __future__ import annotations

import uuid

import pytest
from openlakehouse.pipelines.base import Param, Pipeline, Step, StepOutcome
from sqlalchemy import select


def _ok(ctx):
    ctx.log("hello from step one")
    ctx.quality("slv_x.t", "rows > 0", True, observed=3, expected="> 0")
    ctx.lineage(["brz_x.raw"], ["slv_x.t"])
    return StepOutcome(rows_in=3, rows_out=2, snapshot_id=42, message="ok")


def _boom(ctx):
    raise ValueError("boom")


def _never(ctx):  # pragma: no cover — must not run after a failure
    raise AssertionError("ran after a failed step")


GOOD = Pipeline(
    name="stub_good",
    title="Stub",
    description="two steps",
    domain="test",
    params=[Param("n", "integer", 1)],
    steps=[Step("one", "first", _ok), Step("two", "second", lambda ctx: StepOutcome(rows_out=1))],
)
BAD = Pipeline(
    name="stub_bad",
    title="Stub bad",
    description="fails in the middle",
    domain="test",
    steps=[Step("one", "first", _ok), Step("two", "fails", _boom), Step("three", "never", _never)],
)


@pytest.fixture
def runner(control_db):
    from openlakehouse.pipelines.runner import PipelineRunner

    r = PipelineRunner()
    r.pipelines = {GOOD.name: GOOD, BAD.name: BAD}
    r.execution.pipelines = r.pipelines
    return r


def _create(runner, name: str, **kw) -> str:
    from openlakehouse.db import session_scope

    with session_scope() as db:
        run_id = runner.submit(name, {}, "tester", db=db, **kw)
        db.commit()
    return run_id


def _run(db, run_id):
    from openlakehouse.db import PipelineRun

    with db.session_scope() as s:
        r = s.get(PipelineRun, run_id)
        return r, [(st.name, st.status) for st in r.steps]


def _logs(db, run_id) -> list[str]:
    with db.session_scope() as s:
        return [
            x.message for x in s.scalars(select(db.RunLog).where(db.RunLog.run_id == run_id).order_by(db.RunLog.seq))
        ]


def test_execute_success_records_everything(runner, control_db):
    db = control_db
    run_id = _create(runner, "stub_good")
    assert runner.execution.execute(run_id) == "succeeded"
    run, steps = _run(db, run_id)
    assert run.status == "succeeded" and run.executor == "inprocess" and run.started_at and run.finished_at
    assert steps == [("one", "succeeded"), ("two", "succeeded")]
    with db.session_scope() as s:
        one = s.scalar(select(db.RunStep).where(db.RunStep.run_id == run_id, db.RunStep.name == "one"))
        assert (one.rows_in, one.rows_out, one.snapshot_id, one.message) == (3, 2, "42", "ok")
        q = s.scalars(select(db.QualityResult).where(db.QualityResult.run_id == run_id)).all()
        assert [(x.check, x.status) for x in q] == [("rows > 0", "passed")]
        edges = s.scalars(select(db.LineageEdge).where(db.LineageEdge.run_id == run_id)).all()
        assert [(e.source, e.target, e.step) for e in edges] == [("brz_x.raw", "slv_x.t", "one")]
        ev = s.scalars(select(db.OpenLineageEvent).where(db.OpenLineageEvent.run_id == run_id)).one().payload
    assert ev["job"] == {"namespace": "openlakehouse", "name": "stub_good.one"}
    assert ev["run"]["facets"]["parent"]["run"]["runId"] == str(uuid.UUID(hex=run_id))
    assert ev["outputs"] == [{"namespace": "polaris://lakehouse", "name": "slv_x.t"}]
    logs = _logs(db, run_id)
    assert logs[0].startswith("Run started: pipeline=stub_good attempt=1")
    assert "hello from step one" in logs and logs[-1] == "Run succeeded"


def test_execute_failure_skips_rest_and_queues_retry(runner, control_db):
    db = control_db
    run_id = _create(runner, "stub_bad", max_retries=1, retry_delay_s=30)
    assert runner.execution.execute(run_id) == "failed"
    run, steps = _run(db, run_id)
    assert run.status == "failed" and run.error.startswith("two: boom")
    assert steps == [("one", "succeeded"), ("two", "failed"), ("three", "skipped")]
    with db.session_scope() as s:
        retry = s.scalar(select(db.PipelineRun).where(db.PipelineRun.retry_of == run_id))
        assert retry.status == "queued" and retry.attempt == 2 and retry.trigger == "retry"
        assert retry.not_before is not None and [st.status for st in retry.steps] == ["pending"] * 3
    assert any(m.startswith("Retry scheduled in 30s") for m in _logs(db, run_id))
    # The retry fails too; its policy is exhausted so nothing else is queued.
    assert runner.execution.execute(retry.id) == "failed"
    with db.session_scope() as s:
        assert (
            s.scalar(select(db.PipelineRun).where(db.PipelineRun.retry_of == run_id, db.PipelineRun.attempt == 3))
            is None
        )


def test_a_run_that_cannot_start_is_recorded_and_tried_again(runner, control_db, monkeypatch):
    """A catalog that refuses the platform used to leave the run "running" until the next restart."""
    from openlakehouse.db import PipelineRun

    def refused(*_):
        raise PermissionError("the client is not authorized")

    monkeypatch.setattr(runner.execution, "context", refused)
    run_id = _create(runner, "stub_good", max_retries=1)
    runner._active.add(run_id)
    runner._execute_guarded(run_id)
    r, steps = _run(control_db, run_id)
    assert r.status == "failed" and "PermissionError: the client is not authorized" in r.error and r.finished_at
    assert steps == [("one", "skipped"), ("two", "skipped")] and run_id not in runner._active
    with control_db.session_scope() as s:
        retry = s.scalars(select(PipelineRun).where(PipelineRun.retry_of == run_id)).one()
        assert retry.status == "queued"


def test_claim_is_atomic_and_refuses_non_queued_runs(runner, control_db):
    run_id = _create(runner, "stub_good")
    first = runner.execution.claim(run_id, executor="dagster", external_run_id="dg-1")
    assert first is not None and first.pipeline == "stub_good" and first.params == {"n": 1}
    assert runner.execution.claim(run_id) is None  # already running
    assert runner.execution.execute(run_id) is None  # refused: nothing executes
    run, steps = _run(control_db, run_id)
    assert run.status == "running" and run.external_run_id == "dg-1" and run.executor == "dagster"
    assert steps == [("one", "pending"), ("two", "pending")]

    cancelled = _create(runner, "stub_good")
    assert runner.cancel(cancelled)
    assert runner.execution.execute(cancelled) is None
    assert _run(control_db, cancelled)[0].status == "cancelled"


def test_a_check_with_a_long_name_fits_into_its_column(runner, control_db):
    from openlakehouse.db import QualityResult, RunLog, session_scope

    allowed = "isin(allowed_values=" + ", ".join(f"code {i}" for i in range(60)) + ")"
    step = Step("one", "", lambda ctx: (ctx.quality("slv_x.t", allowed, True), StepOutcome())[1])
    runner.pipelines["stub_good"] = Pipeline("stub_good", "", "", "test", [step])
    run_id = _create(runner, "stub_good")
    assert runner.execution.execute(run_id) == "succeeded"
    with session_scope() as db:
        (check,) = db.scalars(select(QualityResult.check).where(QualityResult.run_id == run_id))
        logged = " ".join(db.scalars(select(RunLog.message).where(RunLog.run_id == run_id)))
    # SQLite takes any length, PostgreSQL refuses more than the column has.
    assert len(check) == QualityResult.__table__.c.check.type.length and check.endswith("…")
    assert allowed in logged


def test_unknown_pipeline_fails_cleanly(runner, control_db):
    run_id = _create(runner, "stub_good")
    runner.execution.pipelines = {}
    assert runner.execution.execute(run_id) == "failed"
    assert _run(control_db, run_id)[0].error == "Unknown pipeline stub_good"


# ---------------------------------------------------------------- Dagster mode (fake GraphQL client)


class FakeDagster:
    def __init__(self) -> None:
        self.launched: list[tuple[str, str, dict]] = []
        self.status: dict[str, str] = {}
        self.terminated: list[str] = []
        self.fail_launch = False

    def launch(self, pipeline, run_id, tags):
        from openlakehouse.pipelines.dagster_client import DagsterError

        if self.fail_launch:
            raise DagsterError("Dagster unreachable: ConnectError")
        ext = f"dg-{len(self.launched) + 1}"
        self.launched.append((pipeline, run_id, tags))
        self.status[ext] = "QUEUED"
        return ext

    def statuses(self, ids):
        return {i: self.status[i] for i in ids if i in self.status}

    def terminate(self, ext):
        self.terminated.append(ext)
        self.status[ext] = "CANCELED"
        return True


@pytest.fixture
def dagster_runner(runner):
    runner.executor = "dagster"
    runner._dagster = FakeDagster()
    return runner


def test_dagster_dispatch_launches_once_and_records_external_id(dagster_runner, control_db):
    r, fake = dagster_runner, dagster_runner._dagster
    run_id = _create(r, "stub_good", trigger="schedule")
    assert r.dispatch_due() == 1
    assert fake.launched == [
        (
            "stub_good",
            run_id,
            {"olh/run_id": run_id, "olh/pipeline": "stub_good", "olh/trigger": "schedule", "olh/attempt": "1"},
        )
    ]
    run, _ = _run(control_db, run_id)
    assert run.status == "queued" and run.external_run_id == "dg-1" and run.executor == "dagster"
    # Launched runs are Dagster's now: later ticks do not launch them again.
    assert r.dispatch_due() == 0 and len(fake.launched) == 1
    # The job's claim records the Dagster run that actually executes it.
    assert r.execution.execute(run_id, executor="dagster", external_run_id="dg-1") == "succeeded"
    from openlakehouse.schemas import run_out

    with control_db.session_scope() as s:
        out = run_out(s.get(control_db.PipelineRun, run_id))
    assert out.external_run_id == "dg-1" and out.executor == "dagster"


def test_control_plane_pipeline_runs_locally_in_dagster_mode(dagster_runner, control_db, monkeypatch):
    """platform_backup needs the control plane's notebook agent and backup volume: in the full profile it must run
    here and never be launched in Dagster (ADR-0024)."""
    from openlakehouse.pipelines import runner as runner_mod

    r, fake = dagster_runner, dagster_runner._dagster
    monkeypatch.setattr(runner_mod, "CONTROL_PLANE_PIPELINES", frozenset({"stub_good"}))
    run_id = _create(r, "stub_good", trigger="schedule")

    ran = []

    class Inline:  # runs the job synchronously so the assertion sees its outcome
        def submit(self, fn, rid):
            ran.append(rid)
            fn(rid)

    monkeypatch.setattr(r, "_pool", Inline())
    assert r.dispatch_due() == 1
    assert fake.launched == [] and ran == [run_id]
    run, _ = _run(control_db, run_id)
    assert run.status == "succeeded" and run.executor == "inprocess" and run.external_run_id is None


def test_dagster_launch_failure_keeps_run_queued_and_retries(dagster_runner, control_db):
    r, fake = dagster_runner, dagster_runner._dagster
    fake.fail_launch = True
    run_id = _create(r, "stub_good")
    assert r.dispatch_due() == 0
    assert r.dispatch_due() == 0
    run, _ = _run(control_db, run_id)
    assert run.status == "queued" and run.external_run_id is None
    assert sum("Dagster launch failed" in m for m in _logs(control_db, run_id)) == 1  # logged once
    fake.fail_launch = False
    assert r.dispatch_due() == 1 and _run(control_db, run_id)[0].external_run_id == "dg-1"


def test_reconcile_against_dagster_status(dagster_runner, control_db):
    r, fake = dagster_runner, dagster_runner._dagster
    lost = _create(r, "stub_good", max_retries=1, retry_delay_s=5)
    alive = _create(r, "stub_good")
    vanished = _create(r, "stub_good")
    r.dispatch_due()
    ext = {run_id: _run(control_db, run_id)[0].external_run_id for run_id in (lost, alive, vanished)}
    r.execution.claim(lost, executor="dagster", external_run_id=ext[lost])
    r.execution.claim(alive, executor="dagster", external_run_id=ext[alive])
    fake.status[ext[lost]] = "FAILURE"  # worker died without recording a result
    fake.status[ext[alive]] = "STARTED"
    del fake.status[ext[vanished]]  # Dagster lost a queued launch → launch again

    assert r.reconcile() == 1
    run, steps = _run(control_db, lost)
    assert run.status == "failed" and "ended with status FAILURE" in run.error
    assert steps == [("one", "skipped"), ("two", "skipped")]
    with control_db.session_scope() as s:
        retry = s.scalar(select(control_db.PipelineRun).where(control_db.PipelineRun.retry_of == lost))
    assert retry is not None and retry.status == "queued"  # the run's retry policy still applies
    assert _run(control_db, alive)[0].status == "running"
    assert _run(control_db, vanished)[0].external_run_id is None
    # A run the worker finished meanwhile is never overwritten.
    fake.status[ext[alive]] = "SUCCESS"
    from openlakehouse.pipelines.execution import ClaimedRun

    r.execution.succeed(r.execution.context(ClaimedRun(alive, "stub_good", {"n": 1}, 1)))
    assert r.reconcile() == 0 and _run(control_db, alive)[0].status == "succeeded"


def test_recover_in_dagster_mode_reconciles_instead_of_failing(dagster_runner, control_db):
    r, fake = dagster_runner, dagster_runner._dagster
    local = _create(r, "stub_good")
    r.execution.claim(local)  # an in-process run interrupted before switching executors
    remote = _create(r, "stub_good")
    r.dispatch_due()
    ext = _run(control_db, remote)[0].external_run_id
    r.execution.claim(remote, executor="dagster", external_run_id=ext)
    fake.status[ext] = "STARTED"
    assert r.recover() == 1
    assert _run(control_db, local)[0].status == "failed"
    assert _run(control_db, remote)[0].status == "running"  # still running in Dagster


def test_cancel_terminates_launched_dagster_run(dagster_runner, control_db):
    r, fake = dagster_runner, dagster_runner._dagster
    run_id = _create(r, "stub_good")
    r.dispatch_due()
    assert r.cancel(run_id)
    assert fake.terminated == ["dg-1"]
    assert r.execution.execute(run_id, executor="dagster", external_run_id="dg-1") is None


def test_inprocess_recover_fails_orphans(runner, control_db):
    run_id = _create(runner, "stub_good")
    runner.execution.claim(run_id)
    assert runner.recover() == 1
    assert _run(control_db, run_id)[0].error.startswith("Interrupted by platform restart")
