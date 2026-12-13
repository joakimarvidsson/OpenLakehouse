"""SQL models (ADR-0026) against the running stack.

A project with two models over the Gold markets table (one refs the other) is built by the ``sql_models``
pipeline; the model tables equal direct SQL, carry lineage, and a rebuild is a new snapshot. A failing data test
leaves the table untouched; a model cannot overwrite a pipeline-owned table; roles are enforced.
Needs the Gold tables from ``test_01_slice`` (built here when run alone).
"""

from __future__ import annotations

import pytest

GOLD = "lakehouse.gld_markets.fct_daily_features"
PARAMS = {"symbols": 12, "seed": 7, "start_date": "2024-01-01", "end_date": "2024-03-31"}


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q})["rows"]


@pytest.fixture(scope="module", autouse=True)
def gold(users):
    if users["analyst"].get("/catalog/tables/gld_markets/fct_daily_features").status_code != 200:
        eng = users["engineer"]
        run = eng.wait_run(eng.ok("POST", "/pipelines/markets_medallion/runs", json={"params": PARAMS})["id"])
        assert run["status"] == "succeeded", run["error"]


@pytest.fixture(scope="module")
def project(users, suffix):
    eng = users["engineer"]
    name = f"models_{suffix}"
    eng.ok("POST", "/projects", json={"name": name, "description": "SQL models e2e"})
    base = f"/projects/{name}/models"
    eng.ok(
        "POST",
        base,
        json={
            "name": "daily_returns",
            "sql": f"SELECT symbol, trade_date, ret_1d FROM {GOLD} WHERE ret_1d IS NOT NULL",
            "tests": [{"type": "not_null", "column": "symbol"}, {"type": "min_rows", "min_rows": 1}],
        },
    )
    eng.ok(
        "POST",
        base,
        json={
            "name": "symbol_summary",
            "description": "Per-symbol return summary",
            "sql": "SELECT symbol, count(*) AS days, avg(ret_1d) AS mean_ret FROM {{ ref('daily_returns') }} "
            "GROUP BY symbol",
            "tests": [{"type": "unique", "column": "symbol"}, {"type": "expression", "expression": "days > 0"}],
        },
    )
    return name, f"mdl_models_{suffix}"


def build(api, project: str, **body) -> dict:
    run = api.ok("POST", f"/projects/{project}/models/build", json=body)
    return api.wait_run(run["id"])


def test_build_matches_direct_sql_with_lineage_and_time_travel(users, project):
    name, ns = project
    eng, ana = users["engineer"], users["analyst"]
    graph = ana.ok("GET", f"/projects/{name}/models-graph")
    assert graph["order"] == ["daily_returns", "symbol_summary"]
    assert f"lakehouse.{ns}.daily_returns" in graph["models"][1]["compiled_sql"]

    run = build(eng, name)
    assert run["status"] == "succeeded", run["error"]
    got = sql(ana, f"SELECT symbol, days, round(mean_ret, 12) FROM lakehouse.{ns}.symbol_summary ORDER BY 1")
    want = sql(
        ana,
        f"SELECT symbol, count(*), round(avg(ret_1d), 12) FROM {GOLD} WHERE ret_1d IS NOT NULL GROUP BY 1 ORDER BY 1",
    )
    assert got == want and len(got) == 12

    lineage = ana.ok("GET", f"/catalog/tables/{ns}/symbol_summary/lineage")
    assert any(e["source"] == f"{ns}.daily_returns" for e in lineage["edges"]), lineage
    lineage = ana.ok("GET", f"/catalog/tables/{ns}/daily_returns/lineage")
    assert any(e["source"] == "gld_markets.fct_daily_features" for e in lineage["edges"]), lineage

    before = ana.ok("GET", f"/catalog/tables/{ns}/symbol_summary")
    assert build(eng, name, select="symbol_summary")["status"] == "succeeded"
    after = ana.ok("GET", f"/catalog/tables/{ns}/symbol_summary")
    assert after["current_snapshot_id"] != before["current_snapshot_id"]
    assert len(after["snapshots"]) > len(before["snapshots"])  # the previous build stays readable (time travel)

    prev = ana.ok("POST", f"/projects/{name}/models/symbol_summary/preview", json={"limit": 5})
    assert prev["row_count"] == 5 and "{{" not in prev["compiled_sql"]


def test_failing_test_leaves_the_table_untouched(users, project):
    name, ns = project
    eng, ana = users["engineer"], users["analyst"]
    if not sql(ana, f"SELECT count(*) FROM lakehouse.{ns}.symbol_summary")[0][0]:
        assert build(eng, name)["status"] == "succeeded"
    snaps = len(ana.ok("GET", f"/catalog/tables/{ns}/symbol_summary")["snapshots"])
    eng.ok("PUT", f"/projects/{name}/models/symbol_summary", json={"tests": [{"type": "min_rows", "min_rows": 10**9}]})
    run = build(eng, name)
    assert run["status"] == "failed" and "was not written" in run["error"]
    assert len(ana.ok("GET", f"/catalog/tables/{ns}/symbol_summary")["snapshots"]) == snaps
    eng.ok("PUT", f"/projects/{name}/models/symbol_summary", json={"tests": []})


def test_models_cannot_target_pipeline_tables_or_write_sql(users, project):
    name, _ = project
    eng = users["engineer"]
    base = f"/projects/{name}/models"
    r = eng.post(base, json={"name": "fct_daily_features", "namespace": "gld_markets", "sql": "SELECT 1 AS x"})
    assert r.status_code == 422
    r = eng.post(base, json={"name": "evil", "sql": f"DELETE FROM {GOLD}"})
    assert r.status_code == 422
    r = eng.post(base, json={"name": "evil", "sql": "SELECT 1; DROP TABLE lakehouse.gld_markets.fct_daily_features"})
    assert r.status_code == 422
    assert users["analyst"].get("/catalog/tables/gld_markets/fct_daily_features").status_code == 200


def test_roles(users, project):
    name, _ = project
    base = f"/projects/{name}/models"
    assert users["viewer"].get(base).status_code == 200
    assert users["viewer"].post(f"{base}/daily_returns/preview", json={}).status_code == 403
    assert users["analyst"].post(base, json={"name": "x", "sql": "SELECT 1"}).status_code == 403
    assert users["analyst"].post(f"{base}/build", json={}).status_code == 403
    assert users["analyst"].delete(f"{base}/daily_returns").status_code == 403
