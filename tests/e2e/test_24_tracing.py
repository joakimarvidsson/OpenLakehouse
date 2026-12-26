"""OpenTelemetry tracing (ADR-0038) against the running stack and a real Jaeger.

Acceptance points OLH_OTEL_ENDPOINT (and Polaris' exporter) at the Jaeger fixture of docker-compose.test.yml. A
request becomes one trace: the API's request span, its DuckDB or pipeline spans, and Polaris' own spans through
propagated W3C trace context. SQL text never reaches a span.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

JAEGER = os.environ.get("OLH_E2E_JAEGER", "http://olh-jaeger:16686")

pytestmark = pytest.mark.skipif(
    "olh-jaeger" not in (os.environ.get("OLH_OTEL_ENDPOINT") or ""), reason="tracing fixture not configured"
)


def _value(v: dict):
    for k in ("stringValue", "boolValue", "doubleValue"):
        if k in v:
            return v[k]
    return int(v["intValue"]) if "intValue" in v else v


def _traces(service: str, operation: str) -> list[dict]:
    """Traces (Jaeger API v3, OTLP JSON) with a span of ``operation``; each trace is
    {"services": set, "spans": [{"name", "service", "parent", "tags"}]}."""
    now = datetime.now(UTC)
    params = {
        "query.service_name": service,
        "query.operation_name": operation,
        "query.start_time_min": (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "query.start_time_max": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "query.search_depth": 200,
    }
    r = httpx.get(f"{JAEGER}/api/v3/traces", params=params, timeout=30)
    if r.status_code == 404:  # no trace yet
        return []
    r.raise_for_status()
    by_id: dict[str, dict] = {}
    for rs in r.json().get("result", {}).get("resourceSpans", []):
        svc = next(_value(a["value"]) for a in rs["resource"]["attributes"] if a["key"] == "service.name")
        for ss in rs.get("scopeSpans", []):
            for sp in ss.get("spans", []):
                t = by_id.setdefault(sp["traceId"], {"services": set(), "spans": []})
                t["services"].add(svc)
                tags = {a["key"]: _value(a["value"]) for a in sp.get("attributes", [])}
                t["spans"].append({"name": sp["name"], "service": svc, "parent": sp.get("parentSpanId"), "tags": tags})
    return list(by_id.values())


def _wait_for(pred, service: str, operation: str, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for t in _traces(service, operation):
            if pred(t):
                return t
        time.sleep(2)
    raise AssertionError(f"no matching trace for {service} {operation!r} within {timeout}s")


def test_sql_request_is_one_trace_without_sql_text(admin):
    marker = f"olh-trace-{uuid.uuid4().hex[:10]}"
    res = admin.ok("POST", "/sql/execute", json={"sql": f"SELECT '{marker}' AS m", "limit": 5})
    qid = res["query_id"]

    def has_query(t):
        return any(s["tags"].get("olh.query_id") == qid for s in t["spans"])

    t = _wait_for(has_query, "openlakehouse-api", "POST /api/sql/execute")
    names = {s["name"] for s in t["spans"]}
    assert "POST /api/sql/execute" in names and "duckdb select" in names
    q = next(s for s in t["spans"] if s["tags"].get("olh.query_id") == qid)
    assert q["tags"]["olh.statement_type"] == "select" and q["tags"]["olh.rows"] == 1
    req = next(s for s in t["spans"] if s["name"] == "POST /api/sql/execute")
    assert req["tags"].get("enduser.id") and req["tags"].get("olh.role") == "admin"
    assert marker not in repr(t)


def test_catalog_calls_continue_into_polaris(admin):
    admin.ok("GET", "/catalog/namespaces")
    t = _wait_for(lambda t: "polaris" in t["services"], "openlakehouse-api", "GET /api/catalog/namespaces", timeout=90)
    assert {"openlakehouse-api", "polaris"} <= t["services"]


def test_pipeline_runs_are_traced_with_their_steps(admin):
    runs = admin.ok("GET", "/pipelines/runs", params={"limit": 50})
    items = runs["items"] if isinstance(runs, dict) else runs
    done = next(r for r in items if r["status"] == "succeeded")

    def is_run(t):
        return any(s["tags"].get("olh.run_id") == done["id"] and s["name"].startswith("pipeline ") for s in t["spans"])

    t = _wait_for(is_run, "openlakehouse-api", f"pipeline {done['pipeline']}")
    steps = [s for s in t["spans"] if s["name"].startswith("step ")]
    assert steps and all(s["tags"]["olh.run_id"] == done["id"] for s in steps)


def test_health_probes_are_not_traced():
    r = httpx.get(f"{JAEGER}/api/v3/operations", params={"service": "openlakehouse-api"}, timeout=30)
    ops = [o["name"] for o in r.json().get("operations", [])]
    # The probes themselves: a person's request such as POST /api/assistant/metrics is traced.
    assert ops and not [o for o in ops if o.split(" ")[-1].startswith(("/api/health", "/api/metrics"))]
