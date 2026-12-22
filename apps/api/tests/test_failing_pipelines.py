"""Pipelines whose latest finished run failed (ADR-0072): the API, the MCP tool and what they leave out."""

from __future__ import annotations

from datetime import timedelta

from test_agent import env  # noqa: F401 — the agent test fixture


def _run(pipeline, status, days_ago, environment="prod", error=None, explanation=None):
    from openlakehouse.db import PipelineRun, RunExplanation, session_scope, utcnow

    at = None if status in ("queued", "running") else utcnow() - timedelta(days=days_ago)
    with session_scope() as db:
        run = PipelineRun(
            pipeline=pipeline,
            status=status,
            environment=environment,
            error=error,
            params={},
            triggered_by="t",
            finished_at=at,
        )
        db.add(run)
        db.flush()
        if explanation:
            db.add(RunExplanation(run_id=run.id, text=explanation, model="m"))
        db.commit()
        return run.id


def test_the_latest_finished_run_decides(env):  # noqa: F811
    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    _run("fixed", "failed", 3)
    _run("fixed", "succeeded", 2)
    _run("old", "failed", 40)
    _run("orders", "failed", 9)  # before the last success: not part of this streak
    _run("orders", "succeeded", 8)
    _run("orders", "failed", 5, error="first")
    last = _run("orders", "failed", 1, error="silver: boom", explanation="A column is gone.")
    _run("orders", "cancelled", 0)
    _run("orders", "running", 0)
    dev = _run("fixed", "failed", 2, environment="dev")

    got = env["req"]("GET", "/pipelines/failing", "viewer").json()
    assert [(g["pipeline"], g["environment"], g["run_id"]) for g in got] == [
        ("orders", "prod", last),
        ("fixed", "dev", dev),
    ]
    first = got[0]
    assert first["error"] == "silver: boom" and first["explanation"] == "A column is gone."
    assert first["failed_runs"] == 2 and first["since"] < first["failed_at"]
    assert "old" in [g["pipeline"] for g in env["req"]("GET", "/pipelines/failing?days=60", "viewer").json()]

    p = Principal(id="v", username="v", role="viewer")
    res = mcp.call_tool(p, {"name": "list_failing_pipelines", "arguments": {}})
    assert [x["run_id"] for x in res["structuredContent"]["pipelines"]] == [last, dev]


def test_it_needs_a_sign_in(env):  # noqa: F811
    assert env["client"].get("/api/pipelines/failing").status_code == 401


def test_the_overview_names_each_failing_pipeline_once(env, monkeypatch):  # noqa: F811
    from openlakehouse.routers import platform

    monkeypatch.setattr(platform, "service_health", lambda: [])
    monkeypatch.setattr(platform, "principal_catalog", lambda p: type("C", (), {"list_namespaces": lambda s: []})())
    _run("fixed", "failed", 3)
    _run("fixed", "succeeded", 2)
    _run("orders", "failed", 2, error="first")
    last = _run("orders", "failed", 1, error="boom")
    alerts = env["req"]("GET", "/overview", "viewer").json()["alerts"]
    assert [(a["level"], a["message"], a["link"]) for a in alerts] == [
        ("warning", "Pipeline orders run failed: boom", f"/pipelines/runs/{last}")
    ]
