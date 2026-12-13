"""Prometheus metrics (ADR-0028): access control, platform gauges, HTTP and SQL series."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families


def _samples(text: str) -> dict[tuple[str, tuple], float]:
    out = {}
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            out[(s.name, tuple(sorted(s.labels.items())))] = s.value
    return out


@pytest.fixture
def client(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.main import create_app

    monkeypatch.setenv("OLH_METRICS_TOKEN", "metrics-token-for-tests-0123456789")
    get_settings.cache_clear()
    now = control_db.utcnow()
    with control_db.session_scope() as s:
        s.add(control_db.User(id="adm", username="adm", role="admin", password_hash="x"))  # noqa: S106
        s.add(control_db.User(id="eng", username="eng", role="engineer", password_hash="x"))  # noqa: S106
        for i, (status, mins) in enumerate([("succeeded", 30), ("failed", 10), ("queued", 5), ("running", 1)]):
            s.add(
                control_db.PipelineRun(
                    id=f"r{i}",
                    pipeline="markets_medallion",
                    params={},
                    triggered_by="eng",
                    status=status,
                    created_at=now - timedelta(minutes=mins),
                    started_at=None if status == "queued" else now - timedelta(minutes=mins),
                    finished_at=now - timedelta(minutes=mins - 2) if status in ("succeeded", "failed") else None,
                )
            )
        s.add(control_db.QualityResult(run_id="r1", table_ident="a.b", check="x", status="failed"))
        s.add(control_db.Schedule(name="t", pipeline="p", cron="", trigger_type="table", created_by="eng"))
        s.commit()
    tc = TestClient(create_app(run_startup=False))
    yield tc
    get_settings.cache_clear()


def _jwt(control_db, username: str) -> str:
    from openlakehouse.security import issue_token

    with control_db.session_scope() as s:
        user = s.query(control_db.User).filter_by(username=username).one()
        return issue_token(user)[0]


def test_metrics_access(client, control_db):
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    eng = {"Authorization": f"Bearer {_jwt(control_db, 'eng')}"}
    assert client.get("/api/metrics", headers=eng).status_code == 403
    adm = {"Authorization": f"Bearer {_jwt(control_db, 'adm')}"}
    assert client.get("/api/metrics", headers=adm).status_code == 200
    r = client.get("/api/metrics", headers={"Authorization": "Bearer metrics-token-for-tests-0123456789"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")


def test_platform_gauges_and_http_series(client):
    hdr = {"Authorization": "Bearer metrics-token-for-tests-0123456789"}
    client.get("/api/health/live")
    client.get("/api/pipelines/runs/doesnotexist")  # 401: unauthenticated, but still counted by template
    s = _samples(client.get("/api/metrics", headers=hdr).text)
    p = (("pipeline", "markets_medallion"),)
    assert s[("olh_pipeline_runs", (("pipeline", "markets_medallion"), ("status", "failed")))] == 1
    assert s[("olh_runs_queued", ())] == 1 and s[("olh_runs_running", ())] == 1
    assert 250 < s[("olh_runs_oldest_queued_age_seconds", ())] < 400
    assert s[("olh_pipeline_last_run_success", p)] == 0  # the latest finished run failed
    assert s[("olh_pipeline_last_run_duration_seconds", p)] == pytest.approx(120, abs=1)
    assert s[("olh_quality_failures_24h", ())] == 1
    assert s[("olh_schedules", (("enabled", "true"), ("trigger", "table")))] == 1
    assert s[("olh_metrics_db_up", ())] == 1
    live = (("method", "GET"), ("route", "/api/health/live"), ("status", "2xx"))
    assert s[("olh_http_requests_total", live)] >= 1
    tmpl = (("method", "GET"), ("route", "/api/pipelines/runs/{run_id}"), ("status", "4xx"))
    assert s[("olh_http_requests_total", tmpl)] >= 1
    assert not any("doesnotexist" in str(k) for k in s)


def test_sql_series(monkeypatch):
    from openlakehouse import metrics

    metrics.observe_sql("duckdb", "succeeded", 0.2)
    s = _samples(metrics.render().decode())
    assert s[("olh_sql_queries_total", (("engine", "duckdb"), ("outcome", "succeeded")))] >= 1
    assert s[("olh_sql_query_duration_seconds_count", (("engine", "duckdb"),))] >= 1


def test_token_compare():
    from openlakehouse.metrics import token_matches

    assert token_matches("abc", "abc") and not token_matches("abc", "abd") and not token_matches("abc", None)
    assert not token_matches("", "")
