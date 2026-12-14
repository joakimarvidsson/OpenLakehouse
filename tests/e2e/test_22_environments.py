"""Dev/test/prod catalog environments (ADR-0034) against the running stack.

Each environment is its own Polaris catalog with the same role grants. A pipeline run in ``dev`` writes only to
the dev catalog (prod snapshots are untouched), the SQL editor and Data Explorer read the environment asked for,
lineage and quality records of dev runs are kept apart from prod, and a table reaches prod only through an
audited, admin-only promotion that copies the current snapshot in one commit.
"""

from __future__ import annotations

import pytest

MARKETS = "slv_markets.ohlcv_daily"
DEV_PARAMS = {"symbols": 3, "seed": 99, "start_date": "2024-02-01", "end_date": "2024-02-29"}


def sql(api, q: str, environment: str = "prod", engine: str = "duckdb"):
    return api.post("/sql/execute", json={"sql": q, "engine": engine, "environment": environment})


def run(api, pipeline: str, params: dict, environment: str) -> dict:
    started = api.ok("POST", f"/pipelines/{pipeline}/runs", json={"params": params, "environment": environment})
    assert started["environment"] == environment
    done = api.wait_run(started["id"], timeout=900)
    if done["status"] != "succeeded":
        logs = "\n".join(e["message"] for e in api.ok("GET", f"/pipelines/runs/{started['id']}/logs"))
        raise AssertionError(f"{pipeline} run {done['status']}: {done['error']}\n{logs}")
    return done


def snapshot(api, ident: str, environment: str = "prod") -> int | None:
    r = api.get(f"/catalog/tables/{ident.replace('.', '/')}", params={"environment": environment})
    return r.json()["current_snapshot_id"] if r.status_code == 200 else None


@pytest.fixture(scope="module")
def dev_markets(users):
    """markets_medallion in dev; returns the prod snapshot of the Silver table seen before the run."""
    eng = users["engineer"]
    before = snapshot(eng, MARKETS)
    run(eng, "markets_medallion", DEV_PARAMS, "dev")
    return before


@pytest.fixture(scope="module")
def sandbox(users, suffix):
    """A small Bronze table ingested into dev only (from a file in the landing zone)."""
    eng = users["engineer"]
    ns, folder = f"brz_e2e_env_{suffix}", f"e2e_env_{suffix}"
    body = "id,sku,qty\n" + "".join(f"{i},sku-{i % 5},{i % 7 + 1}\n" for i in range(1, 26))
    r = eng.c.post("/files/landing", files={"file": ("rows.csv", body.encode())}, data={"folder": folder})
    assert r.status_code == 201, r.text
    run(
        eng,
        "ingest_file",
        {"source": f"landing/{folder}/rows.csv", "target_namespace": ns, "target_table": "rows"},
        "dev",
    )
    return ns


def test_environments_are_listed(users):
    envs = users["viewer"].ok("GET", "/catalog/environments")
    assert [e["name"] for e in envs] == ["prod", "dev", "test"]
    assert envs[0]["default"] and envs[0]["promote_requires"] == "admin"
    assert envs[1]["catalog"].endswith("_dev")


def test_dev_run_leaves_prod_untouched(users, dev_markets):
    a = users["analyst"]
    assert snapshot(a, MARKETS) == dev_markets  # prod Silver has the same snapshot as before the dev run
    dev = sql(a, f"SELECT count(DISTINCT symbol) FROM lakehouse.{MARKETS}", "dev")
    assert dev.status_code == 200, dev.text
    assert dev.json()["rows"] == [[3]] and dev.json()["environment"] == "dev"
    if dev_markets is not None:  # prod was built by earlier suites with more symbols
        assert sql(a, f"SELECT count(DISTINCT symbol) FROM lakehouse.{MARKETS}").json()["rows"][0][0] > 3
    runs = users["engineer"].ok("GET", "/pipelines/runs", params={"pipeline": "markets_medallion", "limit": 5})
    assert any(r["environment"] == "dev" for r in runs)


def test_dev_lineage_and_quality_are_scoped(users, dev_markets):
    v = users["viewer"]
    g = v.ok("GET", f"/catalog/tables/{MARKETS.replace('.', '/')}/lineage", params={"environment": "dev"})
    ids = {n["id"] for n in g["nodes"]}
    assert f"dev:{MARKETS}" in ids and all(not i.startswith(("slv_", "gld_")) for i in ids), ids
    dq = v.ok("GET", f"/catalog/tables/{MARKETS.replace('.', '/')}/quality", params={"environment": "dev"})
    assert dq and all(r["run_id"] for r in dq)


def test_environment_validation(users):
    a = users["analyst"]
    assert sql(a, "SELECT 1", "staging").status_code == 422
    assert a.get("/catalog/namespaces", params={"environment": "staging"}).status_code == 422
    r = users["engineer"].post("/pipelines/markets_medallion/runs", json={"params": {}, "environment": "staging"})
    assert r.status_code == 422
    trino = sql(a, "SELECT 1", "dev", engine="trino")
    assert trino.status_code in (400, 422), trino.text  # Trino serves prod only (422 when it is not deployed)


def test_dev_only_table_and_namespace_creation(users, sandbox, suffix):
    v, eng = users["viewer"], users["engineer"]
    assert sandbox in [n["name"] for n in v.ok("GET", "/catalog/namespaces", params={"environment": "dev"})]
    assert sandbox not in [n["name"] for n in v.ok("GET", "/catalog/namespaces")]
    assert v.get(f"/catalog/tables/{sandbox}/rows").status_code == 404
    ns = f"sbx_e2e_test_{suffix}"
    eng.ok("POST", "/catalog/namespaces", params={"environment": "test"}, json={"name": ns})
    assert ns in [n["name"] for n in v.ok("GET", "/catalog/namespaces", params={"environment": "test"})]
    assert ns not in [n["name"] for n in v.ok("GET", "/catalog/namespaces")]


def test_promotion(users, sandbox):
    eng, adm, v = users["engineer"], users["admin"], users["viewer"]
    body = {"namespace": sandbox, "table": "rows", "from_environment": "dev", "to_environment": "prod"}
    assert users["analyst"].post("/catalog/promote", json=body).status_code == 403
    denied = eng.post("/catalog/promote", json=body)
    assert denied.status_code == 403 and "admin" in denied.text
    assert v.get(f"/catalog/tables/{sandbox}/rows").status_code == 404

    to_test = eng.ok("POST", "/catalog/promote", json={**body, "to_environment": "test"})
    assert to_test["created"] and to_test["rows"] == 25

    src_snap = snapshot(v, f"{sandbox}.rows", "dev")
    out = adm.ok("POST", "/catalog/promote", json=body)
    assert out["created"] and out["rows"] == 25 and out["source_snapshot_id"] == src_snap
    detail = v.ok("GET", f"/catalog/tables/{sandbox}/rows")
    assert detail["properties"]["olh.promoted_from"] == f"dev:{sandbox}.rows@{src_snap}"
    assert sql(users["analyst"], f"SELECT count(*), sum(qty) FROM lakehouse.{sandbox}.rows").json()["rows"] == [
        [25, sum(i % 7 + 1 for i in range(1, 26))]
    ]

    # Promoting again replaces the contents in one new snapshot; the previous one stays time-travelable.
    again = adm.ok("POST", "/catalog/promote", json=body)
    assert not again["created"] and again["snapshot_id"] != out["snapshot_id"]
    assert len(v.ok("GET", f"/catalog/tables/{sandbox}/rows")["snapshots"]) >= 2

    g = v.ok("GET", f"/catalog/tables/{sandbox}/rows/lineage")
    assert any(e["source"] == f"dev:{sandbox}.rows" and e["target"] == f"{sandbox}.rows" for e in g["edges"]), g
    audit = [e for e in adm.ok("GET", "/audit", params={"limit": 200}) if e["action"] == "catalog.promote"]
    assert any(e["outcome"] == "denied" and e["resource"] == f"prod:{sandbox}.rows" for e in audit)
    assert sum(e["outcome"] == "allowed" for e in audit) >= 3
