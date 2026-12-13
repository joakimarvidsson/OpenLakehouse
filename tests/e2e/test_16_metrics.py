"""Prometheus metrics (ADR-0028) against the running stack.

Lite and full: ``/api/metrics`` answers the metrics token and admins with platform gauges, refuses other roles and
bad tokens. Full profile: the bundled Prometheus scrapes the API successfully and has the platform series.
"""

from __future__ import annotations

import os

import httpx
import pytest

from .conftest import API
from .test_04_orchestration import wait_for

FULL = os.environ.get("OLH_E2E_PROFILE", "lite") == "full"
TOKEN = os.environ.get("OLH_METRICS_TOKEN", "")


def test_metrics_endpoint_access_and_content(users):
    assert TOKEN, "OLH_METRICS_TOKEN must be passed to the e2e container"
    r = httpx.get(f"{API}/metrics", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30)
    assert r.status_code == 200, r.text
    body = r.text
    for series in ("olh_runs_queued", "olh_pipeline_runs{", "olh_http_requests_total{", "olh_scheduler_up 1.0"):
        assert series in body, series
    assert "olh_metrics_db_up 1.0" in body
    assert users["admin"].get("/metrics").status_code == 200
    for role in ("engineer", "analyst", "viewer"):
        assert users[role].get("/metrics").status_code == 403
    assert httpx.get(f"{API}/metrics", headers={"Authorization": "Bearer nope"}, timeout=30).status_code == 401
    assert httpx.get(f"{API}/metrics", timeout=30).status_code == 401


@pytest.mark.skipif(not FULL, reason="Prometheus runs in the full profile only")
def test_prometheus_scrapes_the_api():
    prom = "http://prometheus:9090/api/v1/query"

    def scraped():
        r = httpx.get(prom, params={"query": 'up{job="openlakehouse-api"}'}, timeout=10).json()
        res = r["data"]["result"]
        return res and res[0]["value"][1] == "1"

    wait_for(scraped, 120, "Prometheus to scrape the API")
    r = httpx.get(prom, params={"query": "olh_scheduler_up"}, timeout=10).json()
    assert r["data"]["result"][0]["value"][1] == "1"
    rules = httpx.get("http://prometheus:9090/api/v1/rules", timeout=10).json()
    names = {rule["name"] for g in rules["data"]["groups"] for rule in g["rules"]}
    assert "OpenLakehouseSchedulerStopped" in names
