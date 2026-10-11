"""Full profile (ADR-0017): pipelines execute on Dagster, lineage is exported to Marquez.

Skipped unless ``OLH_E2E_PROFILE=full`` (``OLH_ACC_PROFILE=full scripts/acceptance.sh`` sets it).
The control plane stays the run of record and the trigger authority, so the same API calls as in
the lite profile are used; this suite additionally checks Dagster's and Marquez's own APIs.
"""

from __future__ import annotations

import os
import time

import httpx
import pytest

pytestmark = pytest.mark.skipif(os.environ.get("OLH_E2E_PROFILE") != "full", reason="full profile only")

DAGSTER = os.environ.get("OLH_E2E_DAGSTER", "http://dagster-webserver:3000")
MARQUEZ = os.environ.get("OLH_E2E_MARQUEZ", "http://marquez:5000")
PIPELINE = "markets_medallion"
GOOD = {"symbols": 12, "seed": 7, "start_date": "2024-01-01", "end_date": "2024-02-29"}
BAD = {"start_date": "2024-02-01", "end_date": "2024-01-01", "symbols": 3, "seed": 1}
DS_NS = "polaris://lakehouse"


def wait_for(fn, timeout: float, what: str, interval: float = 2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def dagster_run(run_id: str) -> dict:
    q = """query($id: ID!) { runOrError(runId: $id) { __typename
          ... on Run { runId status jobName tags { key value } } } }"""
    r = httpx.post(f"{DAGSTER}/graphql", json={"query": q, "variables": {"id": run_id}}, timeout=30)
    r.raise_for_status()
    out = r.json()["data"]["runOrError"]
    assert out["__typename"] == "Run", out
    return out


def dagster_final(run_id: str) -> dict:
    return wait_for(
        lambda: (d := dagster_run(run_id))["status"] in ("SUCCESS", "FAILURE", "CANCELED") and d,
        120,
        f"Dagster run {run_id} to finish",
    )


def assert_ran_on_dagster(api, run: dict, dagster_status: str) -> dict:
    assert run["executor"] == "dagster", run
    ext = run["external_run_id"]
    assert ext and run["external_url"].endswith(f"/runs/{ext}")
    d = dagster_final(ext)
    assert d["status"] == dagster_status and d["jobName"] == run["pipeline"]
    tags = {t["key"]: t["value"] for t in d["tags"]}
    assert tags["olh/run_id"] == run["id"] and tags["olh/pipeline"] == run["pipeline"]
    logs = [e["message"] for e in api.ok("GET", f"/pipelines/runs/{run['id']}/logs")]
    assert f"Launched as Dagster run {ext}" in logs
    assert any(m.startswith("Run started:") and f"dagster_run={ext}" in m for m in logs)
    return d


def test_platform_reports_dagster_and_marquez(users):
    v = users["viewer"]
    st = v.ok("GET", "/orchestration/status")
    assert st["executor"] == "dagster" and st["scheduler_alive"] is True
    assert st["dagster"]["configured"] and st["dagster"]["reachable"] is True and st["dagster"]["version"]
    assert st["lineage_export"]["endpoint"].endswith("/api/v1/lineage")
    assert st["lineage_export"]["marquez"]["reachable"] is True
    caps = {c["feature"]: c for c in v.ok("GET", "/capabilities")}
    dag = caps["Dagster execution (full profile)"]
    assert dag["active"] is True and dag["runtime"]["executor"] == "dagster" and dag["runtime"]["reachable"] is True
    mq = caps["Marquez lineage export"]
    assert mq["active"] is True and mq["runtime"]["reachable"] is True
    health = {s["name"]: s["status"] for s in users["admin"].ok("GET", "/health")["services"]}
    assert health["dagster"] == "up" and health["marquez"] == "up"


def test_markets_medallion_runs_on_dagster(users):
    eng = users["engineer"]
    run = eng.ok("POST", f"/pipelines/{PIPELINE}/runs", json={"params": GOOD})
    done = eng.wait_run(run["id"])
    assert done["status"] == "succeeded", done["error"]
    assert [s["status"] for s in done["steps"]] == ["succeeded"] * 3
    assert done["steps"][1]["rows_out"] and done["steps"][1]["snapshot_id"]
    assert_ran_on_dagster(eng, done, "SUCCESS")
    logs = [e["message"] for e in eng.ok("GET", f"/pipelines/runs/{run['id']}/logs")]
    assert not [m for m in logs if "OpenLineage export" in m], "lineage export to Marquez failed"
    # The data really landed (same Iceberg tables as the lite profile).
    rows = eng.ok(
        "POST",
        "/sql/execute",
        json={"sql": "SELECT count(*) FROM lakehouse.slv_markets.ohlcv_daily WHERE trade_date >= DATE '2024-02-01'"},
    )["rows"]
    assert rows[0][0] > 0


def test_schedule_fired_run_executes_on_dagster(users, suffix):
    eng = users["engineer"]
    sc = eng.ok(
        "POST",
        "/schedules",
        json={"name": f"full-every-minute-{suffix}", "pipeline": PIPELINE, "cron": "* * * * *", "params": GOOD},
    )
    try:
        run = wait_for(lambda: (r := eng.ok("GET", f"/schedules/{sc['id']}/runs")) and r[0], 90, "the schedule to fire")
        eng.ok("PATCH", f"/schedules/{sc['id']}", json={"enabled": False})
        done = eng.wait_run(run["id"])
        assert done["trigger"] == "schedule" and done["status"] == "succeeded", done["error"]
        assert_ran_on_dagster(eng, done, "SUCCESS")
    finally:
        eng.ok("DELETE", f"/schedules/{sc['id']}")


def test_automatic_retry_executes_on_dagster(users):
    eng = users["engineer"]
    first = eng.ok("POST", f"/pipelines/{PIPELINE}/runs", json={"params": BAD, "max_retries": 1, "retry_delay_s": 1})

    def chain():
        runs = eng.ok("GET", "/pipelines/runs", params={"pipeline": PIPELINE, "limit": 200})
        c = sorted([r for r in runs if first["id"] in (r["id"], r["retry_of"])], key=lambda r: r["attempt"])
        return c if len(c) == 2 and all(r["status"] == "failed" for r in c) else None

    runs = wait_for(chain, 180, "both attempts to fail")
    assert [r["trigger"] for r in runs] == ["manual", "retry"]
    assert runs[1]["error"].startswith("ingest_bronze:")
    exts = [assert_ran_on_dagster(eng, r, "FAILURE")["runId"] for r in runs]
    assert len(set(exts)) == 2
    assert [s["status"] for s in runs[1]["steps"]] == ["failed", "skipped", "skipped"]


def test_dagster_refuses_a_run_that_is_not_queued(users):
    """Launching the job directly for a finished run must not execute it again (atomic claim)."""
    eng = users["engineer"]
    done = eng.wait_run(eng.ok("POST", f"/pipelines/{PIPELINE}/runs", json={"params": GOOD})["id"])
    assert done["status"] == "succeeded"
    m = """mutation($p: ExecutionParams!) {
      launchRun(executionParams: $p) { __typename ... on LaunchRunSuccess { run { runId } } } }"""
    selector = {"repositoryLocationName": "openlakehouse", "repositoryName": "__repository__", "jobName": PIPELINE}
    params = {
        "selector": selector,
        "runConfigData": {"ops": {"olh_claim": {"config": {"run_id": done["id"]}}}},
    }
    r = httpx.post(f"{DAGSTER}/graphql", json={"query": m, "variables": {"p": params}}, timeout=30).json()
    dup = r["data"]["launchRun"]["run"]["runId"]
    assert dagster_final(dup)["status"] == "FAILURE"
    after = eng.ok("GET", f"/pipelines/runs/{done['id']}")
    assert after["status"] == "succeeded" and after["external_run_id"] == done["external_run_id"]
    assert after["finished_at"] == done["finished_at"]


def test_marquez_has_jobs_datasets_and_lineage(users):
    m = httpx.Client(base_url=MARQUEZ, timeout=30)
    namespaces = {n["name"] for n in m.get("/api/v1/namespaces").json()["namespaces"]}
    assert {"openlakehouse", DS_NS} <= namespaces
    jobs = {j["name"] for j in m.get("/api/v1/namespaces/openlakehouse/jobs", params={"limit": 500}).json()["jobs"]}
    assert {f"{PIPELINE}.ingest_bronze", f"{PIPELINE}.refine_silver", f"{PIPELINE}.build_gold"} <= jobs
    ds = m.get(f"/api/v1/namespaces/{DS_NS.replace(':', '%3A').replace('/', '%2F')}/datasets", params={"limit": 500})
    assert ds.status_code == 200, ds.text
    names = {d["name"] for d in ds.json()["datasets"]}
    assert {"brz_markets.ohlcv_raw", "slv_markets.ohlcv_daily", "gld_markets.fct_daily_features"} <= names

    graph = m.get("/api/v1/lineage", params={"nodeId": f"dataset:{DS_NS}:slv_markets.ohlcv_daily", "depth": 3}).json()
    edges = {(e["origin"], e["destination"]) for node in graph["graph"] for e in node["inEdges"] + node["outEdges"]}
    silver_job, gold_job = f"job:openlakehouse:{PIPELINE}.refine_silver", f"job:openlakehouse:{PIPELINE}.build_gold"
    assert (f"dataset:{DS_NS}:brz_markets.ohlcv_raw", silver_job) in edges
    assert (silver_job, f"dataset:{DS_NS}:slv_markets.ohlcv_daily") in edges
    assert (f"dataset:{DS_NS}:slv_markets.ohlcv_daily", gold_job) in edges
    assert (gold_job, f"dataset:{DS_NS}:gld_markets.fct_daily_features") in edges
