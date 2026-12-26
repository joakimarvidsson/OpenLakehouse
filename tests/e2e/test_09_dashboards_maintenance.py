"""Dashboards (ADR-0020) and Iceberg table maintenance (ADR-0021) against the running stack.

Dashboards: CRUD, refresh results equal direct SQL, RBAC (viewer views only; analysts refresh other people's
dashboards with their own role), writes rejected at save and at refresh, parameters bound safely.
Maintenance: a table with many small appends; dry run; expiry to 5 snapshots; compaction; orphan cleanup with a
planted unreferenced file. Needs the Gold tables from ``test_01_slice`` (built here when run alone).
"""

from __future__ import annotations

import contextlib
import os
import time
import uuid

import httpx
import pytest
from pyiceberg.catalog import load_catalog

from .conftest import POLARIS
from .test_02_security import REALM, _token

FULL = os.environ.get("OLH_E2E_PROFILE", "lite") == "full"
GOLD = "lakehouse.gld_markets.fct_daily_features"
PARAMS = {"symbols": 12, "start_date": "2024-01-01", "end_date": "2024-03-31"}
INJECTIONS = ["AAA' OR '1'='1", "x'; DROP TABLE lakehouse.gld_markets.fct_daily_features; --", "$symbol"]


def sql(api, q: str, engine: str = "duckdb") -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": engine})["rows"]


@pytest.fixture(scope="module", autouse=True)
def gold(users):
    if users["analyst"].get("/catalog/tables/gld_markets/fct_daily_features").status_code != 200:
        eng = users["engineer"]
        run = eng.wait_run(eng.ok("POST", "/pipelines/markets_medallion/runs", json={"params": PARAMS})["id"])
        assert run["status"] == "succeeded", run["error"]


@pytest.fixture(scope="module")
def board(users, suffix):
    """The Markets overview template, created on demand by an engineer."""
    eng = users["engineer"]
    me = eng_name(users)
    # never seeded automatically: a fresh user owns no template dashboard until they ask for one
    existing = eng.ok("GET", "/dashboards")
    assert not [d for d in existing if d["template"] == "markets-overview" and d["created_by"] == me]
    d = eng.ok("POST", "/dashboard-templates/markets-overview", json={"name": f"Markets overview {suffix}"})
    return d


def eng_name(users) -> str:
    return users["engineer"].ok("GET", "/auth/me")["username"]


def by_title(d: dict, title: str) -> dict:
    return next(w for w in d["widgets"] if w["title"] == title)


# ------------------------------------------------------------------ dashboards


def test_template_refresh_matches_direct_sql(users, board):
    eng = users["engineer"]
    assert board["template"] == "markets-overview" and len(board["widgets"]) == 7
    res = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})
    assert res["last_refreshed_at"]
    results = res["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results

    direct = sql(eng, f"SELECT count(*), count(DISTINCT symbol), count(DISTINCT trade_date) FROM {GOLD}")[0]
    assert results[by_title(board, "Rows")["id"]]["rows"] == [[direct[0]]]
    assert results[by_title(board, "Symbols")["id"]]["rows"] == [[direct[1]]]
    assert results[by_title(board, "Trading days")["id"]]["rows"] == [[direct[2]]]
    line = results[by_title(board, "Price of the euro in the most traded currencies since the first day (%)")["id"]]
    assert line["row_count"] == 8 * direct[2] and [c["name"] for c in line["columns"]] == [
        "trade_date",
        "symbol",
        "change_pct",
    ]
    hist = results[by_title(board, "Daily returns of all symbols (0.5% buckets)")["id"]]
    observations = sum(r[1] for r in hist["rows"])
    assert observations == sql(eng, f"SELECT count(*) FROM {GOLD} WHERE ret_1d IS NOT NULL")[0][0]
    vol = results[by_title(board, "Volatility by symbol")["id"]]
    assert vol["row_count"] == direct[1]

    # A parameter narrows every widget; the result equals the same filter in direct SQL.
    symbol = sql(eng, f"SELECT min(symbol) FROM {GOLD}")[0][0]
    one = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={"params": {"symbol": symbol}})["results"]
    assert one[by_title(board, "Rows")["id"]]["rows"] == sql(
        eng, f"SELECT count(*) FROM {GOLD} WHERE symbol = '{symbol}'"
    )

    # Cached results are served to viewers without running SQL.
    cached = users["viewer"].ok("GET", f"/dashboards/{board['id']}/results")["results"]
    assert cached[by_title(board, "Rows")["id"]]["rows"] == [[direct[0]]]
    assert cached[by_title(board, "Rows")["id"]]["refreshed_by"] == eng_name(users)


def test_viewer_can_view_but_not_edit_or_refresh(users, board):
    v = users["viewer"]
    assert any(d["id"] == board["id"] and d["can_edit"] is False for d in v.ok("GET", "/dashboards"))
    assert v.ok("GET", f"/dashboards/{board['id']}")["widgets"]
    w = board["widgets"][0]
    for method, path, body in (
        ("PATCH", f"/dashboards/{board['id']}", {"name": "hijacked"}),
        ("DELETE", f"/dashboards/{board['id']}", None),
        ("POST", f"/dashboards/{board['id']}/widgets", {"title": "x", "sql": "SELECT 1"}),
        ("PATCH", f"/dashboards/{board['id']}/widgets/{w['id']}", {"title": "x"}),
        ("POST", f"/dashboards/{board['id']}/refresh", {}),
        ("POST", "/dashboards", {"name": "viewer board"}),
        ("POST", "/dashboard-templates/markets-overview", {}),
    ):
        r = v.request(method, path, json=body)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
    assert users["viewer"].ok("GET", f"/dashboards/{board['id']}")["name"] == board["name"]


def test_analyst_cannot_edit_an_engineers_dashboard_but_refreshes_with_own_role(users, board):
    a = users["analyst"]
    assert a.patch(f"/dashboards/{board['id']}", json={"name": "x"}).status_code == 403
    res = a.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert all(r["refreshed_role"] == "analyst" and r["status"] == "ok" for r in res.values())


def test_writes_are_rejected_at_save_and_at_refresh(users, suffix):
    eng, ana = users["engineer"], users["analyst"]
    target = f"lakehouse.gld_markets.stolen_{suffix}"
    ctas = f"CREATE TABLE {target} AS SELECT * FROM {GOLD}"
    r = eng.post("/dashboards", json={"name": f"bad {suffix}", "widgets": [{"title": "w", "sql": ctas}]})
    assert r.status_code == 422 and "SELECT" in r.text
    sq = eng.ok("POST", "/sql/saved", json={"name": f"rows {suffix}", "sql": f"SELECT count(*) AS n FROM {GOLD}"})
    d = eng.ok(
        "POST",
        "/dashboards",
        json={
            "name": f"engineer board {suffix}",
            "widgets": [{"title": "n", "saved_query_id": sq["id"], "chart": {"type": "kpi", "y": ["n"]}}],
        },
    )
    widget = d["widgets"][0]["id"]
    assert ana.ok("POST", f"/dashboards/{d['id']}/refresh", json={})["results"][widget]["status"] == "ok"
    # The engineer turns the saved query behind the widget into a CTAS. Refreshing as the analyst — and as the
    # engineer — is rejected; nothing is created.
    eng.ok("PATCH", f"/sql/saved/{sq['id']}", json={"sql": ctas})
    for who in ("analyst", "engineer"):
        res = users[who].ok("POST", f"/dashboards/{d['id']}/refresh", json={})["results"][widget]
        assert res["status"] == "rejected" and "SELECT" in res["error"], res
    assert eng.get(f"/catalog/tables/gld_markets/stolen_{suffix}").status_code == 404
    audit = users["admin"].ok("GET", "/audit", params={"limit": 300})
    assert any(e["action"] == "dashboard.refresh" and e["outcome"] == "denied" for e in audit)
    assert ana.post(f"/dashboards/{d['id']}/widgets", json={"title": "x", "sql": ctas}).status_code == 403


def test_a_dashboard_shows_data_that_was_loaded_after_it_was_opened(users, suffix):
    """DuckDB remembers which schemas there are. Before 1.22.0, a dashboard then found no table for 20 minutes."""
    eng, ns = users["engineer"], f"gld_later_{suffix}"
    board = eng.ok("POST", "/dashboards", json={"name": f"Later {suffix}"})
    widget = {
        "title": "n",
        "sql": f"SELECT count(*) AS n FROM lakehouse.{ns}.t",
        "chart": {"type": "kpi", "y": ["n"]},
    }
    eng.ok("POST", f"/dashboards/{board['id']}/widgets", json=widget)

    def shown() -> dict:
        return next(iter(eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"].values()))

    assert shown()["status"] == "error"
    sql(eng, f"CREATE SCHEMA lakehouse.{ns}")
    sql(eng, f"CREATE TABLE lakehouse.{ns}.t AS SELECT 1 AS a")
    time.sleep(4)
    assert (shown()["status"], shown()["rows"]) == ("ok", [[1]])
    sql(eng, f"DROP TABLE lakehouse.{ns}.t")


def test_parameter_injection_is_harmless(users, board):
    eng = users["engineer"]
    before = sql(eng, f"SELECT count(*) FROM {GOLD}")[0][0]
    rows_widget = by_title(board, "Rows")["id"]
    for payload in INJECTIONS:
        res = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={"params": {"symbol": payload}})["results"]
        assert res[rows_widget]["status"] == "ok" and res[rows_widget]["rows"] == [[0]], (payload, res[rows_widget])
    assert sql(eng, f"SELECT count(*) FROM {GOLD}")[0][0] == before
    bad = eng.post(f"/dashboards/{board['id']}/refresh", json={"params": {"symbol); DROP": "x"}})
    assert bad.status_code == 422
    assert (
        eng.post(f"/dashboards/{board['id']}/refresh", json={"params": {"start_date": "1 OR 1=1"}}).status_code == 422
    )


@pytest.mark.skipif(not FULL, reason="Trino runs in the full profile only")
def test_trino_widget_binds_parameters(users, suffix):
    eng = users["engineer"]
    symbol = sql(eng, f"SELECT min(symbol) FROM {GOLD}")[0][0]
    d = eng.ok(
        "POST",
        "/dashboards",
        json={
            "name": f"trino board {suffix}",
            "parameters": [{"name": "symbol", "type": "string", "default": symbol}],
            "widgets": [
                {
                    "title": "n",
                    "engine": "trino",
                    "sql": f"SELECT count(*) AS n FROM {GOLD} WHERE symbol = $symbol",
                    "chart": {"type": "kpi", "y": ["n"]},
                }
            ],
        },
    )
    w = d["widgets"][0]["id"]
    res = users["analyst"].ok("POST", f"/dashboards/{d['id']}/refresh", json={})["results"][w]
    assert res["status"] == "ok" and res["rows"] == sql(eng, f"SELECT count(*) FROM {GOLD} WHERE symbol = '{symbol}'")
    inj = users["analyst"].ok("POST", f"/dashboards/{d['id']}/refresh", json={"params": {"symbol": INJECTIONS[0]}})
    assert inj["results"][w]["rows"] == [[0]]


# ------------------------------------------------------------------ table maintenance

NS = "sbx_maint_e2e"


@contextlib.contextmanager
def writer_catalog():
    """A temporary Polaris principal in the writer principal role (to plant an orphan file in the table)."""
    root = {
        "Authorization": "Bearer " + _token(os.environ["OLH_POLARIS_ROOT_ID"], os.environ["OLH_POLARIS_ROOT_SECRET"]),
        **REALM,
    }
    name = f"e2e_maint_{uuid.uuid4().hex[:8]}"
    m = f"{POLARIS}/api/management/v1"
    r = httpx.post(f"{m}/principals", headers=root, json={"principal": {"name": name}})
    r.raise_for_status()
    creds = r.json()["credentials"]
    try:
        httpx.put(
            f"{m}/principals/{name}/principal-roles", headers=root, json={"principalRole": {"name": "olh_writers"}}
        ).raise_for_status()
        yield load_catalog(
            name,
            type="rest",
            uri=f"{POLARIS}/api/catalog",
            warehouse="lakehouse",
            credential=f"{creds['clientId']}:{creds['clientSecret']}",
            scope="PRINCIPAL_ROLE:ALL",
            **{"oauth2-server-uri": f"{POLARIS}/api/catalog/v1/oauth/tokens"},
            **{
                "header.Polaris-Realm": REALM["Polaris-Realm"],
                "header.X-Iceberg-Access-Delegation": "vended-credentials",
            },
        )
    finally:
        httpx.delete(f"{m}/principals/{name}", headers=root)


def checksum(api, table: str, snapshot: str | None = None) -> list:
    at = f" AT (VERSION => {snapshot})" if snapshot else ""
    return sql(
        api,
        "SELECT count(*), sum(id), round(sum(px), 6), "
        "md5(string_agg(id::VARCHAR || ':' || symbol || ':' || px::VARCHAR, ',' ORDER BY id)) "
        f"FROM {table}{at}",
    )[0]


def maint(api, table: str, **params) -> tuple[dict, list[dict]]:
    run = api.ok("POST", "/pipelines/table_maintenance/runs", json={"params": {"tables": table, **params}})
    run = api.wait_run(run["id"])
    hist = api.ok("GET", f"/catalog/tables/{table.replace('.', '/')}/maintenance", params={"limit": 50})["history"]
    return run, [h for h in hist if h["run_id"] == run["id"]]


@pytest.fixture(scope="module")
def small_files_table(users, suffix):
    eng = users["engineer"]
    ns = f"{NS}_{suffix}"
    eng.ok("POST", "/catalog/namespaces", json={"name": ns})
    t = f"lakehouse.{ns}.events"
    # DuckDB's Iceberg writer supports CREATE TABLE (columns) + INSERT (not CTAS): 24 INSERTs → 24 small data files.
    eng.ok("POST", "/sql/execute", json={"sql": f"CREATE TABLE {t} (id BIGINT, symbol VARCHAR, px DOUBLE)"})
    eng.ok("POST", "/sql/execute", json={"sql": f"INSERT INTO {t} VALUES (0, 'AAA', 0.5)"})
    for i in range(1, 24):
        eng.ok(
            "POST",
            "/sql/execute",
            json={"sql": f"INSERT INTO {t} VALUES ({2 * i - 1}, 'BBB', {i}.25), ({2 * i}, 'CCC', {i}.75)"},
        )
    return f"{ns}.events"


def test_maintenance_is_engineer_only_and_validates_parameters(users, small_files_table):
    for role in ("viewer", "analyst"):
        r = users[role].post("/pipelines/table_maintenance/runs", json={"params": {"tables": small_files_table}})
        assert r.status_code == 403
    eng = users["engineer"]
    for bad in (
        {"tables": "events"},
        {"tables": small_files_table, "retain_last": 0},
        {"tables": small_files_table, "operations": "vacuum"},
        {"tables": small_files_table, "orphan_older_than_hours": 0.000001},
    ):
        assert eng.post("/pipelines/table_maintenance/runs", json={"params": bad}).status_code == 422, bad
    caps = {c["feature"]: c for c in eng.ok("GET", "/capabilities")}
    assert caps["Table maintenance (compaction, snapshot expiry, orphan files)"]["status"] == "implemented"


def test_dry_run_reports_without_changing_anything(users, small_files_table):
    eng = users["engineer"]
    t = f"lakehouse.{small_files_table}"
    ns, name = small_files_table.split(".")
    before = eng.ok("GET", f"/catalog/tables/{ns}/{name}/maintenance")
    assert before["snapshot_count"] >= 20 and before["data_files"] >= 20
    data = checksum(eng, t)
    run, recs = maint(eng, small_files_table, retain_last=5, older_than_hours=0, min_input_files=5)  # dry_run default
    assert run["status"] == "succeeded", run["error"]
    by_op = {r["operation"]: r for r in recs}
    assert all(r["dry_run"] for r in recs) and set(by_op) == {
        "rewrite_data_files",
        "expire_snapshots",
        "remove_orphan_files",
    }
    assert by_op["expire_snapshots"]["detail"]["expired_snapshots"] == before["snapshot_count"] - 5
    assert by_op["rewrite_data_files"]["detail"]["files_to_rewrite"] == before["data_files"]
    after = eng.ok("GET", f"/catalog/tables/{ns}/{name}/maintenance")
    assert (after["snapshot_count"], after["data_files"]) == (before["snapshot_count"], before["data_files"])
    assert checksum(eng, t) == data
    assert after["last_maintenance"] is None  # dry runs are not maintenance


def test_expire_keeps_five_snapshots_and_the_data(users, small_files_table):
    eng = users["engineer"]
    t = f"lakehouse.{small_files_table}"
    ns, name = small_files_table.split(".")
    data = checksum(eng, t)
    run, recs = maint(
        eng, small_files_table, operations="expire_snapshots", dry_run=False, retain_last=5, older_than_hours=0
    )
    assert run["status"] == "succeeded", run["error"]
    assert recs[0]["detail"]["deleted_files"] > 0
    detail = eng.ok("GET", f"/catalog/tables/{ns}/{name}")
    assert len(detail["snapshots"]) == 5
    assert checksum(eng, t) == data
    for s in detail["snapshots"]:  # every retained snapshot is still readable
        assert sql(eng, f"SELECT count(*) FROM {t} AT (VERSION => {s['snapshot_id']})")[0][0] > 0
    m = eng.ok("GET", f"/catalog/tables/{ns}/{name}/maintenance")
    assert m["snapshot_count"] == 5 and m["last_maintenance"]["operation"] == "expire_snapshots"


def test_compaction_reduces_files_and_keeps_data(users, small_files_table):
    eng = users["engineer"]
    t = f"lakehouse.{small_files_table}"
    ns, name = small_files_table.split(".")
    data = checksum(eng, t)
    before = eng.ok("GET", f"/catalog/tables/{ns}/{name}/maintenance")
    oldest = min(eng.ok("GET", f"/catalog/tables/{ns}/{name}")["snapshots"], key=lambda s: s["timestamp"])
    old_data = checksum(eng, t, oldest["snapshot_id"])
    run, recs = maint(eng, small_files_table, operations="rewrite_data_files", dry_run=False, min_input_files=5)
    assert run["status"] == "succeeded", run["error"]
    detail = recs[0]["detail"]
    assert detail["engine"] == ("spark" if FULL else "pyiceberg")
    after = eng.ok("GET", f"/catalog/tables/{ns}/{name}/maintenance")
    assert after["data_files"] < before["data_files"] and after["data_files"] <= 2, (before, after)
    assert checksum(eng, t) == data
    assert checksum(eng, t, oldest["snapshot_id"]) == old_data  # retained snapshots still read their old files
    assert after["avg_file_size_bytes"] > before["avg_file_size_bytes"]


def test_orphan_cleanup_removes_a_planted_file_and_keeps_referenced_ones(users, small_files_table):
    eng = users["engineer"]
    t = f"lakehouse.{small_files_table}"
    ns, name = small_files_table.split(".")
    info = eng.ok("GET", f"/catalog/tables/{ns}/{name}/maintenance")
    floor = info["orphan_min_age_s"]
    if floor > 60:
        pytest.skip(
            f"orphan safety floor is {floor}s; scripts/acceptance.sh deploys with a 10 s floor (OLH_ENVIRONMENT=test)"
        )
    data = checksum(eng, t)
    snaps = [s["snapshot_id"] for s in eng.ok("GET", f"/catalog/tables/{ns}/{name}")["snapshots"]]
    # Every retained snapshot reads exactly as before (a lite compaction's delete snapshot legitimately reads 0 rows).
    reads = {s: sql(eng, f"SELECT count(*) FROM {t} AT (VERSION => {s})")[0][0] for s in snaps}
    with writer_catalog() as cat:
        tbl = cat.load_table(small_files_table)
        planted = f"{tbl.metadata.location.rstrip('/')}/data/planted-orphan-{uuid.uuid4().hex[:8]}.parquet"
        with tbl.io.new_output(planted).create() as f:
            f.write(b"not referenced by any snapshot")
        assert tbl.io.new_input(planted).exists()

        # Default window (72 h): the new file is unreferenced but too young → kept.
        run, recs = maint(eng, small_files_table, operations="remove_orphan_files", dry_run=False)
        assert run["status"] == "succeeded", run["error"]
        assert recs[0]["detail"]["deleted_files"] == 0 and recs[0]["detail"]["kept_too_recent"] >= 1
        assert tbl.io.new_input(planted).exists()

        time.sleep(floor + 3)
        window_h = (floor + 1) / 3600
        run, recs = maint(
            eng, small_files_table, operations="remove_orphan_files", dry_run=True, orphan_older_than_hours=window_h
        )
        assert planted in recs[0]["detail"]["orphans"] and tbl.io.new_input(planted).exists()
        run, recs = maint(
            eng, small_files_table, operations="remove_orphan_files", dry_run=False, orphan_older_than_hours=window_h
        )
        assert run["status"] == "succeeded", run["error"]
        assert planted in recs[0]["detail"]["orphans"] and recs[0]["detail"]["deleted_files"] >= 1
        assert not tbl.io.new_input(planted).exists()
        assert recs[0]["detail"]["referenced_files"] > 0

    assert checksum(eng, t) == data
    for s in snaps:  # all referenced files are still there: every snapshot reads as before
        assert sql(eng, f"SELECT count(*) FROM {t} AT (VERSION => {s})")[0][0] == reads[s]
