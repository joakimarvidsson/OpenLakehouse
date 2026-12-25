"""Security tests that bypass the UI: API RBAC, raw SQL, the Polaris catalog API, and object storage.

They prove that authorisation is enforced by the backend services themselves, not by hidden buttons.
"""

from __future__ import annotations

import contextlib
import os
import uuid

import httpx
import pytest
from pyarrow import fs

from .conftest import API, POLARIS, S3

REALM = {"Polaris-Realm": os.environ.get("OLH_POLARIS_REALM", "OPENLAKEHOUSE")}


def _token(cid: str, secret: str) -> str:
    r = httpx.post(
        f"{POLARIS}/api/catalog/v1/oauth/tokens",
        auth=(cid, secret),
        headers=REALM,
        data={"grant_type": "client_credentials", "scope": "PRINCIPAL_ROLE:ALL"},
    )
    r.raise_for_status()
    return r.json()["access_token"]


@contextlib.contextmanager
def reader_principal():
    """Temporary Polaris principal holding exactly the platform's read-only principal role."""
    root = {
        "Authorization": "Bearer " + _token(os.environ["OLH_POLARIS_ROOT_ID"], os.environ["OLH_POLARIS_ROOT_SECRET"]),
        **REALM,
    }
    name = f"e2e_reader_{uuid.uuid4().hex[:8]}"
    m = f"{POLARIS}/api/management/v1"
    r = httpx.post(f"{m}/principals", headers=root, json={"principal": {"name": name}})
    r.raise_for_status()
    creds = r.json()["credentials"]
    try:
        httpx.put(
            f"{m}/principals/{name}/principal-roles", headers=root, json={"principalRole": {"name": "olh_readers"}}
        ).raise_for_status()
        yield creds["clientId"], creds["clientSecret"]
    finally:
        httpx.delete(f"{m}/principals/{name}", headers=root)


# --- API / RBAC ---------------------------------------------------------------------------------


def test_viewer_cannot_run_sql_or_pipelines(users):
    v = users["viewer"]
    assert v.post("/sql/execute", json={"sql": "SELECT 1"}).status_code == 403
    assert v.post("/pipelines/markets_medallion/runs", json={"params": {}}).status_code == 403
    assert v.get("/users").status_code == 403


def test_analyst_cannot_write_via_sql(users):
    a = users["analyst"]
    for sql in (
        "DELETE FROM lakehouse.gld_markets.fct_daily_features",
        "INSERT INTO lakehouse.slv_markets.ohlcv_daily SELECT * FROM lakehouse.slv_markets.ohlcv_daily",
        "DROP TABLE lakehouse.gld_markets.dim_symbol",
        "CREATE TABLE lakehouse.sbx_x.t AS SELECT 1 AS a",
    ):
        r = a.post("/sql/execute", json={"sql": sql})
        assert r.status_code == 403, (sql, r.status_code, r.text)
    assert a.post("/pipelines/markets_medallion/runs", json={"params": {}}).status_code == 403
    assert a.post("/catalog/namespaces", json={"name": "sbx_denied"}).status_code == 403


def test_engine_escape_hatches_blocked(users):
    e = users["engineer"]
    for sql in (
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_text('http://polaris:8182/q/health')",
        "ATTACH 'postgres:dbname=openlakehouse host=postgres' AS pg",
        "COPY (SELECT 1) TO '/tmp/x.csv'",
        "SET lock_configuration = false",
        "INSTALL postgres",
        "CREATE SECRET s (TYPE s3, KEY_ID 'a', SECRET 'b')",
    ):
        r = e.post("/sql/execute", json={"sql": sql})
        assert r.status_code in (400, 403), (sql, r.status_code, r.text)


def test_create_table_as_works_without_local_files(users):
    """DuckDB's own version needs the local file system, which is switched off above."""
    e, t = users["engineer"], "lakehouse.sbx_e2e_ctas.totals"
    assert e.post("/catalog/namespaces", json={"name": "sbx_e2e_ctas"}).status_code in (201, 409)
    e.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS {t}"})
    made = e.ok("POST", "/sql/execute", json={"sql": f"CREATE TABLE {t} AS SELECT sum(i) AS n FROM range(4) r(i)"})
    assert made["statement_type"] == "create" and made["rows"] == [[1]]
    assert users["analyst"].ok("POST", "/sql/execute", json={"sql": f"SELECT n FROM {t}"})["rows"] == [[6]]
    e.ok("POST", "/sql/execute", json={"sql": f"DROP TABLE {t}"})


def test_denials_are_audited(users):
    users["viewer"].post("/sql/execute", json={"sql": "SELECT 1"})
    events = users["admin"].ok("GET", "/audit", params={"limit": 200})
    assert any(ev["outcome"] == "denied" and ev["action"] in ("authz", "sql.execute") for ev in events)
    assert users["engineer"].get("/audit").status_code == 403


def test_disabled_user_loses_access_immediately(users, admin, suffix):
    pw = f"pw-{uuid.uuid4().hex}"
    u = admin.ok("POST", "/users", json={"username": f"e2e_tmp_{suffix}", "password": pw, "role": "analyst"})
    from .conftest import login

    s = login(f"e2e_tmp_{suffix}", pw)
    assert s.get("/auth/me").status_code == 200
    admin.ok("PATCH", f"/users/{u['id']}", json={"disabled": True})
    assert s.get("/auth/me").status_code == 401
    assert httpx.post(f"{API}/auth/login", json={"username": f"e2e_tmp_{suffix}", "password": pw}).status_code == 401


# --- Catalog (direct Polaris REST, no OpenLakehouse API involved) -----------------------------------


def _catalog_headers(cid: str, secret: str) -> tuple[dict, str]:
    h = {"Authorization": "Bearer " + _token(cid, secret), **REALM, "X-Iceberg-Access-Delegation": "vended-credentials"}
    prefix = httpx.get(f"{POLARIS}/api/catalog/v1/config", params={"warehouse": "lakehouse"}, headers=h).json()[
        "overrides"
    ]["prefix"]
    return h, f"{POLARIS}/api/catalog/v1/{prefix}"


def test_reader_principal_cannot_modify_catalog():
    with reader_principal() as (cid, secret):
        h, base = _catalog_headers(cid, secret)
        assert httpx.get(f"{base}/namespaces/gld_markets/tables/fct_daily_features", headers=h).status_code == 200
        assert httpx.post(f"{base}/namespaces", headers=h, json={"namespace": ["sbx_denied"]}).status_code == 403
        assert httpx.delete(f"{base}/namespaces/gld_markets/tables/dim_symbol", headers=h).status_code == 403
        r = httpx.post(
            f"{base}/namespaces/gld_markets/tables/dim_symbol",
            headers=h,
            json={"updates": [{"action": "set-properties", "updates": {"pwned": "1"}}], "requirements": []},
        )
        assert r.status_code == 403


def test_bad_catalog_credentials_rejected():
    r = httpx.post(
        f"{POLARIS}/api/catalog/v1/oauth/tokens",
        auth=("nobody", "wrong"),
        headers=REALM,
        data={"grant_type": "client_credentials", "scope": "PRINCIPAL_ROLE:ALL"},
    )
    assert r.status_code in (400, 401)
    assert (
        httpx.get(f"{POLARIS}/api/catalog/v1/config", params={"warehouse": "lakehouse"}, headers=REALM).status_code
        == 401
    )


# --- Object storage --------------------------------------------------------------------------------


def _s3(**kw) -> fs.S3FileSystem:
    return fs.S3FileSystem(endpoint_override=S3, scheme="http", region="us-east-1", **kw)


def test_anonymous_object_storage_denied():
    with pytest.raises(OSError, match="ACCESS_DENIED|AccessDenied|403"):
        _s3(anonymous=True).get_file_info(fs.FileSelector("lakehouse/warehouse", recursive=True))


def test_vended_read_credentials_are_read_only_and_path_scoped():
    with reader_principal() as (cid, secret):
        h, base = _catalog_headers(cid, secret)
        body = httpx.get(f"{base}/namespaces/gld_markets/tables/fct_daily_features", headers=h).json()
        conf, loc = body["config"], body["metadata"]["location"].removeprefix("s3://")
        s3 = _s3(
            access_key=conf["s3.access-key-id"],
            secret_key=conf["s3.secret-access-key"],
            session_token=conf["s3.session-token"],
        )
        assert s3.get_file_info(fs.FileSelector(f"{loc}/metadata"))  # can read its own table
        with pytest.raises(OSError, match="ACCESS_DENIED|AccessDenied|403"):
            with s3.open_output_stream(f"{loc}/data/injected.parquet") as f:
                f.write(b"x")
        bucket_root = loc.split("/", 1)[0]
        with pytest.raises(OSError, match="ACCESS_DENIED|AccessDenied|403"):
            s3.get_file_info(fs.FileSelector(f"{bucket_root}/warehouse", recursive=True))
