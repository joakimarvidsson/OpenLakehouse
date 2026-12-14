"""OpenTelemetry tracing (ADR-0038): request, SQL and pipeline spans; nothing sensitive recorded."""

from __future__ import annotations

import duckdb
import pytest
from fastapi.testclient import TestClient
from openlakehouse import tracing
from openlakehouse.pipelines.base import Pipeline, Step, StepOutcome
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

SECRET_LITERAL = "s3cr3t-literal-4242"  # noqa: S105 - a marker that must not appear in spans


@pytest.fixture(scope="module")
def spans():
    exporter = InMemorySpanExporter()
    assert tracing.configure(exporter=exporter)
    return exporter


@pytest.fixture
def client(control_db, spans):
    from openlakehouse.main import create_app
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    with control_db.session_scope() as s:
        s.add(control_db.User(id="u-42", username="alice", role="engineer", password_hash="x"))  # noqa: S106
        s.commit()
    app = create_app(run_startup=False)
    FastAPIInstrumentor.instrument_app(app, excluded_urls=tracing.EXCLUDED_URLS)
    spans.clear()
    yield TestClient(app)
    FastAPIInstrumentor.uninstrument_app(app)


def _token(control_db) -> str:
    from openlakehouse.security import issue_token

    with control_db.session_scope() as s:
        return issue_token(s.get(control_db.User, "u-42"))[0]


def test_tracing_is_off_without_an_endpoint(monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.delenv("OLH_OTEL_ENDPOINT", raising=False)
    get_settings.cache_clear()
    assert get_settings().otel_endpoint is None
    saved = tracing._configured
    tracing._configured = False
    try:
        assert tracing.configure() is False
    finally:
        tracing._configured = saved


def test_request_span_names_the_route_and_caller_not_the_user_name(client, control_db, spans):
    r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {_token(control_db)}"})
    assert r.status_code == 200, r.text
    (req,) = [s for s in spans.get_finished_spans() if s.kind.name == "SERVER"]
    assert req.attributes["http.route"] == "/api/auth/me"
    assert req.attributes["enduser.id"] == "u-42" and req.attributes["olh.role"] == "engineer"
    assert "alice" not in repr(dict(req.attributes))


def test_health_is_not_traced(client, spans):
    assert client.get("/api/health/live").status_code == 200
    assert [s for s in spans.get_finished_spans() if s.kind.name == "SERVER"] == []


def test_query_span_has_type_and_rows_but_never_sql_text(spans, monkeypatch):
    from openlakehouse.lakehouse.query import QueryService

    svc = QueryService()
    conn = duckdb.connect()
    monkeypatch.setattr(svc, "_for", lambda access, environment="prod", principal=None: conn)
    spans.clear()
    with tracing.span("parent"):
        res = svc.execute(f"SELECT '{SECRET_LITERAL}' AS x UNION ALL SELECT 'b'", "read", 10)
    assert res.row_count == 2
    got = {s.name: s for s in spans.get_finished_spans()}
    q = got["duckdb select"]
    assert q.parent.span_id == got["parent"].context.span_id
    assert q.attributes["olh.statement_type"] == "select" and q.attributes["olh.rows"] == 2
    assert q.attributes["db.system.name"] == "duckdb" and q.attributes["olh.access"] == "read"
    assert SECRET_LITERAL not in repr([dict(s.attributes) for s in got.values()])


def _ok(ctx):
    return StepOutcome(rows_in=5, rows_out=4)


def _boom(ctx):
    raise ValueError("boom")


@pytest.mark.parametrize("fails", [False, True])
def test_pipeline_run_is_a_span_with_one_child_per_step(control_db, spans, fails):
    from openlakehouse.db import session_scope
    from openlakehouse.pipelines.runner import PipelineRunner

    pipe = Pipeline(
        name="stub_traced",
        title="Stub",
        description="",
        domain="test",
        steps=[Step("one", "first", _ok), Step("two", "second", _boom if fails else _ok)],
    )
    r = PipelineRunner()
    r.pipelines = {pipe.name: pipe}
    r.execution.pipelines = r.pipelines
    with session_scope() as db:
        run_id = r.submit(pipe.name, {}, "tester", db=db)
        db.commit()
    spans.clear()
    assert r.execution.execute(run_id) == ("failed" if fails else "succeeded")
    got = {s.name: s for s in spans.get_finished_spans()}
    run = got["pipeline stub_traced"]
    assert run.attributes["olh.run_id"] == run_id and run.attributes["olh.environment"] == "prod"
    assert got["step one"].parent.span_id == run.context.span_id
    assert got["step one"].attributes["olh.rows_out"] == 4
    if fails:
        assert run.status.status_code.name == "ERROR" and run.attributes["olh.failed_step"] == "two"
        assert got["step two"].status.status_code.name == "ERROR"
        assert any(e.name == "exception" for e in got["step two"].events)
    else:
        assert run.attributes["olh.status"] == "succeeded" and run.status.status_code.name == "UNSET"
