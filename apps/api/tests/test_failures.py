"""The assistant explains failed runs that nobody was watching (ADR-0071): local model only, a viewer's tools."""

from __future__ import annotations

from datetime import timedelta

import pytest
from test_agent import call, env  # noqa: F401 — the agent test fixture


@pytest.fixture
def failures(monkeypatch):
    """Runs what the scheduler queues at once, in the test's thread."""
    from openlakehouse import agent_tasks, failures

    class Now:
        def submit(self, fn, *args):
            fn(*args)

    monkeypatch.setattr(agent_tasks, "_pool", Now())
    return failures


def _failed(error="bronze: HTTP 503 after 12 tries", ago=1, **kw):
    from openlakehouse.db import PipelineRun, RunLog, session_scope, utcnow

    values = {"trigger": "schedule", "status": "failed", **kw}
    with session_scope() as db:
        run = PipelineRun(
            pipeline="markets_medallion",
            params={},
            triggered_by="schedule:daily",
            error=error,
            finished_at=utcnow() - timedelta(minutes=ago),
            **values,
        )
        db.add(run)
        db.flush()
        db.add(RunLog(run_id=run.id, level="ERROR", message="the source answered 503"))
        db.commit()
        return run.id


def _explanation(env, run_id):  # noqa: F811
    return env["req"]("GET", f"/pipelines/runs/{run_id}", "viewer").json()["explanation"]


def test_a_failed_scheduled_run_is_explained_on_the_run(env, failures):  # noqa: F811
    run = _failed()
    assert _explanation(env, run) is None
    env["local"].script = [
        call("get_run", {"run_id": run}),
        call("run_sql", {"sql": "SELECT 1"}),
        call("propose_memory", {"note": "the source is flaky"}),
        {"content": "The source was down (503). Try again later."},
    ]
    assert failures.explain_due() == run
    e = _explanation(env, run)
    assert e["text"] == "The source was down (503). Try again later." and e["model"] and e["same_as"] is None
    asked = env["local"].requests[-1]
    results = [m["content"] for m in asked["messages"] if m["role"] == "tool"]
    assert "the source answered 503" in results[0]
    assert "requires role" in results[1] and env["sql"] == []  # a viewer cannot read rows
    assert results[2].startswith("Error")  # nobody is there to confirm a proposal
    assert not [t for t in asked["tools"] if t["function"]["name"].startswith("propose_")]
    assert failures.explain_due() is None  # once


def test_the_same_error_is_explained_once_a_day(env, failures):  # noqa: F811
    first = _failed("bronze: HTTP 503 after 12 tries", ago=5)
    env["local"].script = [{"content": "The source was down."}]
    assert failures.explain_due() == first
    second = _failed("bronze: HTTP 503 after 9 tries")  # the numbers differ, the error does not
    n = len(env["local"].requests)
    assert failures.explain_due() is None
    assert len(env["local"].requests) == n
    e = _explanation(env, second)
    assert e["text"] == "The source was down." and e["same_as"] == first
    other = _failed("silver: column price is missing")
    env["local"].script = [{"content": "A column is gone."}]
    assert failures.explain_due() == other
    assert _explanation(env, other)["same_as"] is None


@pytest.mark.parametrize(
    "run",
    [
        {"trigger": "manual"},  # the person who started it sees it fail
        {"max_retries": 2, "attempt": 1},  # it will be tried again
        {"status": "succeeded"},
        {"ago": 120},  # old news
    ],
)
def test_other_runs_are_left_alone(env, failures, run):  # noqa: F811
    _failed(**run)
    assert failures.explain_due() is None and env["local"].requests == []


def test_the_last_attempt_is_explained(env, failures):  # noqa: F811
    run = _failed(trigger="retry", max_retries=2, attempt=3)
    env["local"].script = [{"content": "Down three times."}]
    assert failures.explain_due() == run


def test_it_can_be_turned_off_and_never_uses_a_cloud_model(env, failures, monkeypatch):  # noqa: F811
    from openlakehouse import llm
    from openlakehouse.config import get_settings

    _failed()
    monkeypatch.setenv("OLH_ASSISTANT_EXPLAIN_FAILURES", "false")
    get_settings.cache_clear()
    assert failures.explain_due() is None
    monkeypatch.delenv("OLH_ASSISTANT_EXPLAIN_FAILURES")
    monkeypatch.setenv("OLH_ASSISTANT_URL", "")
    monkeypatch.setenv("OLH_ASSISTANT_FALLBACKS", "openrouter")
    monkeypatch.setenv("OLH_ASSISTANT_OPENROUTER_API_KEY", "k")
    get_settings.cache_clear()
    assert [p.local for p in llm.providers()] == [False]
    assert failures.explain_due() is None


def test_a_model_that_is_down_is_recorded_and_not_asked_again(env, failures):  # noqa: F811
    from openlakehouse.db import RunExplanation, session_scope

    run = _failed()
    env["local"].server.shutdown()
    env["local"].server.server_close()
    assert failures.explain_due() == run
    with session_scope() as db:
        row = db.get(RunExplanation, run)
        assert row.error and row.text is None
    assert _explanation(env, run) is None and failures.explain_due() is None


def test_at_most_twenty_a_day(env, failures, monkeypatch):  # noqa: F811
    monkeypatch.setattr(failures, "MAX_PER_DAY", 1)
    _failed("a: broken")
    env["local"].script = [{"content": "It broke."}]
    assert failures.explain_due()
    _failed("b: also broken")
    assert failures.explain_due() is None
