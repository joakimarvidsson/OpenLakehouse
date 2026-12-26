"""M1 vertical slice: sign in → project → namespace → Bronze/Silver/Gold → SQL → time travel →
second engine → lineage/quality → persistence. Mirrors ACCEPTANCE.md steps 1–11, 18."""

from __future__ import annotations

import os

import pyarrow.compute as pc
import pytest
from pyiceberg.catalog import load_catalog

from .conftest import POLARIS, S3

PARAMS = {"start_date": "2024-01-01", "end_date": "2024-03-29", "symbols": 12}
state: dict = {}


def test_health(admin):
    h = admin.ok("GET", "/health")
    assert h["status"] == "ok", h
    assert {s["name"] for s in h["services"]} >= {"postgres", "polaris", "object-storage", "lakehouse-catalog"}


def test_unauthenticated_rejected(admin):
    import httpx

    from .conftest import API

    assert httpx.get(f"{API}/catalog/namespaces").status_code == 401
    assert httpx.get(f"{API}/catalog/namespaces", headers={"Authorization": "Bearer forged"}).status_code == 401


def test_create_project(users, suffix):
    p = users["engineer"].ok(
        "POST", "/projects", json={"name": f"e2e-markets-{suffix}", "template": "markets-research"}
    )
    assert p["template"] == "markets-research"
    assert any(x["id"] == p["id"] for x in users["viewer"].ok("GET", "/projects"))


def test_register_schema(users, suffix):
    ns = f"sbx_e2e_{suffix}"
    users["engineer"].ok("POST", "/catalog/namespaces", json={"name": ns, "properties": {"owner": "e2e"}})
    names = [n["name"] for n in users["analyst"].ok("GET", "/catalog/namespaces")]
    assert ns in names
    bad = users["engineer"].post("/catalog/namespaces", json={"name": "nolayerprefix"})
    assert bad.status_code == 422


def test_run_medallion_pipeline(users):
    run = users["engineer"].ok("POST", "/pipelines/markets_medallion/runs", json={"params": PARAMS})
    run = users["engineer"].wait_run(run["id"])
    assert run["status"] == "succeeded", run["error"]
    steps = {s["name"]: s for s in run["steps"]}
    assert [s["name"] for s in run["steps"]] == ["ingest_bronze", "refine_silver", "build_gold"]
    assert all(s["status"] == "succeeded" for s in steps.values())
    assert steps["ingest_bronze"]["rows_out"] > 0
    # Real rates of the European Central Bank (ADR-0116): each one is usable.
    assert steps["refine_silver"]["rows_out"] == steps["refine_silver"]["rows_in"]
    logs = users["viewer"].ok("GET", f"/pipelines/runs/{run['id']}/logs")
    assert any("Run succeeded" in entry["message"] for entry in logs)
    state["run1"] = run


def test_bronze_silver_gold_tables_exist(users):
    a = users["analyst"]
    layers = {n["name"]: n["layer"] for n in a.ok("GET", "/catalog/namespaces")}
    assert layers["brz_markets"] == "bronze" and layers["slv_markets"] == "silver" and layers["gld_markets"] == "gold"
    gold = a.ok("GET", "/catalog/tables/gld_markets/fct_daily_features")
    assert gold["format_version"] == 2
    assert gold["total_records"] > 0
    assert any(p["transform"] == "month" for p in gold["partition_spec"])
    cols = {c["name"] for c in gold["schema"]}
    assert {"symbol", "trade_date", "ret_1d", "vol_20d", "ret_1d_xs_rank", "target_ret_fwd_5d"} <= cols
    state["gold_snapshot_1"] = gold["current_snapshot_id"]


def test_silver_is_clean(users):
    a = users["analyst"]
    r = a.ok(
        "POST",
        "/sql/execute",
        json={
            "sql": """
        SELECT count(*) AS n,
               count(*) - count(DISTINCT (symbol, trade_date)) AS dup_keys,
               sum(CASE WHEN close <= 0 OR close IS NULL THEN 1 ELSE 0 END) AS invalid
        FROM lakehouse.slv_markets.ohlcv_daily"""
        },
    )
    n, dups, invalid = r["rows"][0]
    assert n > 0 and dups == 0 and invalid == 0
    rej = a.ok(
        "POST",
        "/sql/execute",
        json={"sql": "SELECT count(*) FROM lakehouse.slv_markets.ohlcv_rejects"},
    )
    assert rej["rows"] == [[0]]
    # A rate that anyone can look up: one euro was 1.0956 US dollars on 2 January 2024.
    known = "SELECT close FROM lakehouse.slv_markets.ohlcv_daily WHERE symbol = 'EURUSD' AND trade_date = '2024-01-02'"
    assert a.ok("POST", "/sql/execute", json={"sql": known})["rows"] == [[1.0956]]


def test_sql_query_gold(users):
    r = users["analyst"].ok(
        "POST",
        "/sql/execute",
        json={
            "sql": """
        SELECT symbol, count(*) AS days, avg(ret_1d) AS avg_ret
        FROM lakehouse.gld_markets.fct_daily_features GROUP BY symbol ORDER BY symbol""",
            "limit": 100,
        },
    )
    assert r["row_count"] == PARAMS["symbols"]
    assert [c["name"] for c in r["columns"]] == ["symbol", "days", "avg_ret"]
    hist = users["analyst"].ok("GET", "/sql/history")
    assert hist[0]["status"] == "succeeded"


def test_incremental_run_and_time_travel(users):
    eng = users["engineer"]
    before = eng.ok("POST", "/sql/execute", json={"sql": "SELECT count(*) FROM lakehouse.slv_markets.ohlcv_daily"})[
        "rows"
    ][0][0]
    params = dict(PARAMS, start_date="2024-04-01", end_date="2024-04-30")
    run = eng.wait_run(eng.ok("POST", "/pipelines/markets_medallion/runs", json={"params": params})["id"])
    assert run["status"] == "succeeded", run["error"]
    silver_step = next(s for s in run["steps"] if s["name"] == "refine_silver")
    # only the new batch was read from Bronze (watermark), not the full history
    assert silver_step["rows_in"] < before
    after = eng.ok("POST", "/sql/execute", json={"sql": "SELECT count(*) FROM lakehouse.slv_markets.ohlcv_daily"})[
        "rows"
    ][0][0]
    assert after > before
    gold = users["analyst"].ok("GET", "/catalog/tables/gld_markets/fct_daily_features")
    assert gold["current_snapshot_id"] != state["gold_snapshot_1"]
    assert len(gold["snapshots"]) >= 2
    old = users["analyst"].ok(
        "POST",
        "/sql/execute",
        json={
            "sql": f"SELECT max(trade_date) FROM lakehouse.gld_markets.fct_daily_features "
            f"AT (VERSION => {state['gold_snapshot_1']})"
        },
    )["rows"][0][0]
    new = users["analyst"].ok(
        "POST", "/sql/execute", json={"sql": "SELECT max(trade_date) FROM lakehouse.gld_markets.fct_daily_features"}
    )["rows"][0][0]
    assert old < "2024-04-01" <= new
    prev = users["analyst"].ok(
        "GET",
        "/catalog/tables/gld_markets/fct_daily_features/preview",
        params={"snapshot_id": state["gold_snapshot_1"], "limit": 5},
    )
    assert prev["row_count"] == 5


def test_rerun_is_idempotent(users):
    eng = users["engineer"]
    q = {"sql": "SELECT count(*), sum(close) FROM lakehouse.slv_markets.ohlcv_daily"}
    before = eng.ok("POST", "/sql/execute", json=q)["rows"][0]
    run = eng.wait_run(eng.ok("POST", "/pipelines/markets_medallion/runs", json={"params": PARAMS})["id"])
    assert run["status"] == "succeeded", run["error"]
    after = eng.ok("POST", "/sql/execute", json=q)["rows"][0]
    assert after[0] == before[0] and abs(after[1] - before[1]) < 1e-6


def test_second_engine_reads_same_table(users):
    """PyIceberg (Arrow/Rust reader) reads the committed Gold table directly from Polaris and must
    agree with DuckDB. Credentials: a dedicated read-only principal (see test_02_security)."""
    from .test_02_security import reader_principal

    with reader_principal() as (cid, secret):
        cat = load_catalog(
            "e2e",
            type="rest",
            uri=f"{POLARIS}/api/catalog",
            warehouse="lakehouse",
            credential=f"{cid}:{secret}",
            scope="PRINCIPAL_ROLE:ALL",
            **{"oauth2-server-uri": f"{POLARIS}/api/catalog/v1/oauth/tokens"},
            **{
                "header.Polaris-Realm": os.environ.get("OLH_POLARIS_REALM", "OPENLAKEHOUSE"),
                "header.X-Iceberg-Access-Delegation": "vended-credentials",
            },
        )
        tbl = cat.load_table("gld_markets.fct_daily_features").scan().to_arrow()
    duck = users["analyst"].ok(
        "POST",
        "/sql/execute",
        json={
            "sql": """
        SELECT count(*), round(sum(ret_1d), 9), round(sum(vol_20d), 9), min(trade_date)::VARCHAR,
               max(trade_date)::VARCHAR FROM lakehouse.gld_markets.fct_daily_features"""
        },
    )["rows"][0]
    assert tbl.num_rows == duck[0]
    assert round(pc.sum(tbl["ret_1d"]).as_py(), 9) == pytest.approx(duck[1], abs=1e-7)
    assert round(pc.sum(tbl["vol_20d"]).as_py(), 9) == pytest.approx(duck[2], abs=1e-7)
    assert str(pc.min(tbl["trade_date"]).as_py()) == duck[3]
    assert str(pc.max(tbl["trade_date"]).as_py()) == duck[4]
    assert S3  # storage endpoint is vended by Polaris; nothing is configured client-side


def test_lineage_and_quality(users):
    v = users["viewer"]
    g = v.ok("GET", "/catalog/tables/gld_markets/fct_daily_features/lineage")
    edges = {(e["source"], e["target"]) for e in g["edges"]}
    assert ("slv_markets.ohlcv_daily", "gld_markets.fct_daily_features") in edges
    assert ("brz_markets.ohlcv_raw", "slv_markets.ohlcv_daily") in edges
    q = v.ok("GET", "/catalog/tables/slv_markets/ohlcv_daily/quality", params={"limit": 500})
    assert any(c["check"] == "unique (symbol, trade_date)" and c["status"] == "passed" for c in q)
    # Pandera data contracts (ADR-0011) are recorded rule by rule.
    pandera = {c["check"]: c["status"] for c in q if c["check"].startswith("pandera: ")}
    assert pandera.get("pandera: symbol is EUR and the currency") == "passed"
    assert pandera.get("pandera: unique (symbol, trade_date)") == "passed"
    assert len(pandera) >= 10 and set(pandera.values()) == {"passed"}
    gq = v.ok("GET", "/catalog/tables/gld_markets/fct_daily_features/quality", params={"limit": 500})
    assert any(c["check"].startswith("pandera: ret_1d_xs_rank: in_range(min_value=0, max_value=1") for c in gq)
    # Across all tables (ADR-0066), only checks whose latest result did not pass are listed.
    issues = v.ok("GET", "/catalog/quality-issues")
    assert all(i["status"] != "passed" and i["since"] for i in issues)
    assert not any(i["table"] == "ohlcv_daily" and i["check"].startswith("pandera: ") for i in issues)
    # What reads a table (ADR-0068), from stored SQL and recorded lineage.
    usage = v.ok("GET", "/catalog/tables/slv_markets/ohlcv_daily/usage")
    assert usage["exists"] and any(u["kind"] == "pipeline" for u in usage["used_by"])
    ol = v.ok("GET", "/lineage/openlineage")
    assert ol and ol[0]["eventType"] == "COMPLETE" and ol[0]["job"]["namespace"] == "openlakehouse"


def test_explorer_profile_and_search(users):
    a = users["analyst"]
    prof = a.ok("GET", "/catalog/tables/gld_markets/fct_daily_features/profile")
    assert prof["row_count"] > 0 and any(c["name"] == "ret_1d" for c in prof["columns"])
    hits = a.ok("GET", "/catalog/search", params={"q": "vol_20d"})
    assert any(h["kind"] == "column" and h["table"] == "fct_daily_features" for h in hits)


def test_export_csv_and_parquet(users):
    import io

    import pyarrow.parquet as pq

    sql = "SELECT symbol, trade_date, close FROM lakehouse.gld_markets.fct_daily_features LIMIT 50"
    csv = users["analyst"].post("/sql/export", json={"sql": sql, "format": "csv"})
    assert csv.status_code == 200 and csv.text.splitlines()[0].replace('"', "") == "symbol,trade_date,close"
    pqr = users["analyst"].post("/sql/export", json={"sql": sql, "format": "parquet"})
    assert pq.read_table(io.BytesIO(pqr.content)).num_rows == 50


def test_overview_and_compute(users):
    o = users["viewer"].ok("GET", "/overview")
    assert any(t["table"] == "fct_daily_features" and t["layer"] == "gold" for t in o["tables"])
    assert o["recent_runs"] and o["resources"]["cpu_count"] >= 1
    caps = users["viewer"].ok("GET", "/capabilities")
    assert any(c["status"] == "planned" for c in caps) and any(c["status"] == "implemented" for c in caps)
