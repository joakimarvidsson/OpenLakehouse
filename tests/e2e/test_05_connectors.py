"""M2 ingestion connectors against the live stack (ADR-0016).

Sources are local and synthetic only:
* a ``olh_demo_source`` database on the platform's own Postgres, read through a least-privilege
  role created here with a random password (the platform's credentials never go into a connection),
* the ``synthetic-api`` fixture (infra/compose/fixtures/synthetic_api.py), started by scripts/test-e2e.sh,
* files generated here and uploaded to the landing zone.
No schedules are left behind (the persistence fingerprint must stay stable).
"""

from __future__ import annotations

import io
import os
import uuid

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from psycopg import sql

PG_HOST = os.environ.get("OLH_E2E_PG_HOST", "postgres")
DEMO_DB = "olh_demo_source"
READER = "olh_demo_reader"
API_FIXTURE = os.environ.get("OLH_E2E_SYNTHETIC_API", "http://synthetic-api:8000")


def q(api, query: str) -> list:
    return api.ok("POST", "/sql/execute", json={"sql": query})["rows"]


def run(api, pipeline: str, params: dict, expect: str = "succeeded") -> dict:
    started = api.ok("POST", f"/pipelines/{pipeline}/runs", json={"params": params})
    done = api.wait_run(started["id"], timeout=300)
    if done["status"] != expect:
        logs = api.ok("GET", f"/pipelines/runs/{started['id']}/logs")
        text = "\n".join(e["message"] for e in logs)
        raise AssertionError(f"{pipeline} run {done['status']}: {done['error']}\n{text}")
    return done


def all_logs(api, run_ids: list[str]) -> str:
    return "\n".join(e["message"] for r in run_ids for e in api.ok("GET", f"/pipelines/runs/{r}/logs"))


@pytest.fixture(scope="module")
def ns(suffix) -> str:
    return f"brz_e2e_conn_{suffix}"


# ------------------------------------------------------------------------------------ Postgres source
def _admin_pg(dbname: str = "postgres") -> psycopg.Connection:
    user, pw = os.environ.get("OLH_PG_USER"), os.environ.get("OLH_PG_PASSWORD")
    if not user or not pw:
        pytest.fail("OLH_PG_USER/OLH_PG_PASSWORD not passed to the e2e container (scripts/test-e2e.sh does this)")
    return psycopg.connect(host=PG_HOST, user=user, password=pw, dbname=dbname, autocommit=True, connect_timeout=10)


@pytest.fixture(scope="module")
def pg_source() -> dict:
    """Create the demo source DB/table (300 deterministic rows) and a read-only role; return its credentials."""
    reader_pw = f"rd-{uuid.uuid4().hex}"
    with _admin_pg() as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DEMO_DB,)).fetchone():
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DEMO_DB)))
        exists = c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        c.execute(
            sql.SQL(verb + " ROLE {} WITH LOGIN PASSWORD {}").format(sql.Identifier(READER), sql.Literal(reader_pw))
        )
    with _admin_pg(DEMO_DB) as c:
        c.execute("DROP TABLE IF EXISTS public.orders")
        c.execute(
            """CREATE TABLE public.orders (
                   id integer PRIMARY KEY, customer text NOT NULL, amount numeric(10, 2) NOT NULL,
                   status text NOT NULL, updated_at timestamptz NOT NULL)"""
        )
        c.execute(
            """INSERT INTO public.orders
               SELECT i, 'cust-' || (i % 37), round((i * 7 % 1000) / 10.0 + 1, 2),
                      (ARRAY['new', 'paid', 'shipped'])[1 + i % 3],
                      TIMESTAMPTZ '2024-01-01 00:00:00+00' + i * INTERVAL '1 minute'
               FROM generate_series(1, 300) AS i"""
        )
        c.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(DEMO_DB), sql.Identifier(READER)))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(READER)))
        c.execute(sql.SQL("GRANT SELECT ON public.orders TO {}").format(sql.Identifier(READER)))
    return {"user": READER, "password": reader_pw}


@pytest.fixture(scope="module")
def pg_conn(users, suffix, pg_source) -> dict:
    body = {
        "name": f"pg-demo-{suffix}",
        "kind": "postgres",
        "description": "Synthetic demo source on the platform Postgres",
        "config": {"host": PG_HOST, "port": 5432, "database": DEMO_DB, "username": pg_source["user"]},
        "secret": pg_source["password"],
    }
    r = users["engineer"].c.post("/connections", json=body)
    assert r.status_code == 201, r.text
    assert pg_source["password"] not in r.text
    return r.json()


def test_connection_rbac_and_secret_handling(users, suffix, pg_conn, pg_source):
    body = {
        "name": f"nope-{suffix}",
        "kind": "postgres",
        "config": {"host": PG_HOST, "database": DEMO_DB, "username": "x"},
        "secret": "x-secret-x",
    }
    assert users["viewer"].c.post("/connections", json=body).status_code == 403
    assert users["analyst"].c.post("/connections", json=body).status_code == 403
    assert users["viewer"].c.post(f"/connections/{pg_conn['id']}/test").status_code == 403
    assert users["viewer"].c.delete(f"/connections/{pg_conn['id']}").status_code == 403
    assert pg_conn["has_secret"] is True and "secret" not in pg_conn
    for who in ("viewer", "engineer", "admin"):
        listing = users[who].c.get("/connections")
        assert listing.status_code == 200 and pg_source["password"] not in listing.text
        one = users[who].c.get(f"/connections/{pg_conn['id']}")
        assert one.status_code == 200 and pg_source["password"] not in one.text
    # Credentials are rejected anywhere but the secret.
    bad = {**body, "name": f"bad-{suffix}", "config": {**body["config"], "password": "x"}}
    assert users["engineer"].c.post("/connections", json=bad).status_code == 422
    audit = users["admin"].ok("GET", "/audit", params={"limit": 500})
    created = [a for a in audit if a["action"] == "connection.create" and a["resource"] == pg_conn["name"]]
    assert created and all(pg_source["password"] not in (a["detail"] or "") for a in audit)


def test_connection_test_endpoint(users, suffix, pg_conn):
    ok = users["engineer"].ok("POST", f"/connections/{pg_conn['id']}/test")
    assert ok["ok"] is True, ok
    wrong_pw = f"wrong-{uuid.uuid4().hex}"
    bad = users["engineer"].ok(
        "POST",
        "/connections",
        json={
            "name": f"pg-wrong-{suffix}",
            "kind": "postgres",
            "config": {"host": PG_HOST, "database": DEMO_DB, "username": READER},
            "secret": wrong_pw,
        },
    )
    res = users["engineer"].ok("POST", f"/connections/{bad['id']}/test")
    assert res["ok"] is False and "authentication failed" in res["message"]
    assert wrong_pw not in res["message"]
    users["engineer"].ok("DELETE", f"/connections/{bad['id']}")


def test_ingest_sql_append_then_incremental(users, ns, pg_conn, pg_source):
    eng = users["engineer"]
    params = {
        "connection": pg_conn["name"],
        "table": "public.orders",
        "target_namespace": ns,
        "target_table": "orders",
        "incremental_column": "id",
    }
    first = run(eng, "ingest_sql", params)
    assert first["steps"][0]["rows_in"] == 300 and first["steps"][0]["rows_out"] == 300
    assert q(eng, f"SELECT count(*), count(DISTINCT id), max(id) FROM lakehouse.{ns}.orders")[0] == [300, 300, 300]

    with _admin_pg(DEMO_DB) as c:
        c.execute(
            """INSERT INTO public.orders SELECT i, 'late', 5.00, 'new', now() FROM generate_series(301, 350) AS i"""
        )
    second = run(eng, "ingest_sql", params)
    assert second["steps"][0]["rows_in"] == 50
    rows = q(eng, f"SELECT count(*), count(DISTINCT id), count(DISTINCT _batch_id) FROM lakehouse.{ns}.orders")
    assert rows[0] == [350, 350, 2]
    third = run(eng, "ingest_sql", params)  # nothing new
    assert third["steps"][0]["rows_in"] == 0
    assert q(eng, f"SELECT count(*) FROM lakehouse.{ns}.orders")[0][0] == 350

    meta = q(eng, f"SELECT DISTINCT _source FROM lakehouse.{ns}.orders")
    assert meta == [[f"postgres://{PG_HOST}:5432/{DEMO_DB}/public.orders"]]
    detail = eng.ok("GET", f"/catalog/tables/{ns}/orders")
    assert detail["properties"]["olh.watermark.id"] == "350"
    cols = {c["name"] for c in detail["schema"]}
    assert cols >= {"id", "amount", "updated_at", "_source", "_batch_id", "_ingested_at"}

    lineage = eng.ok("GET", f"/catalog/tables/{ns}/orders/lineage")
    sources = [e["source"] for e in lineage["edges"]]
    assert f"postgres://{PG_HOST}:5432/{DEMO_DB}/public.orders" in sources
    checks = {x["check"] for x in eng.ok("GET", f"/catalog/tables/{ns}/orders/quality")}
    assert "schema drift vs existing table" in checks

    logs = all_logs(eng, [first["id"], second["id"], third["id"]])
    assert pg_source["password"] not in logs and "Watermark id advanced to 350" in logs
    for r in (first, second, third):
        assert pg_source["password"] not in str(r["params"])


def test_ingest_sql_merge_with_query(users, ns, pg_conn, pg_source):
    eng = users["engineer"]
    params = {
        "connection": pg_conn["name"],
        "query": "SELECT id, customer, amount, status, updated_at FROM public.orders",
        "target_namespace": ns,
        "target_table": "orders_merged",
        "mode": "merge",
        "merge_keys": "id",
        "incremental_column": "updated_at",
    }
    first = run(eng, "ingest_sql", params)
    assert first["steps"][0]["rows_out"] == 350
    with _admin_pg(DEMO_DB) as c:
        c.execute("UPDATE public.orders SET amount = 999.99, status = 'refunded', updated_at = now() WHERE id = 7")
    second = run(eng, "ingest_sql", params)
    assert second["steps"][0]["rows_in"] == 1
    assert "0 inserted, 1 updated" in second["steps"][0]["message"]
    rows = q(
        eng,
        f"SELECT count(*), max(CAST(amount AS DOUBLE)), max(status) FROM lakehouse.{ns}.orders_merged WHERE id = 7",
    )
    assert rows[0] == [1, 999.99, "refunded"]
    assert q(eng, f"SELECT count(*), count(DISTINCT id) FROM lakehouse.{ns}.orders_merged")[0] == [350, 350]
    assert pg_source["password"] not in all_logs(eng, [first["id"], second["id"]])


def test_pipeline_params_are_validated(users, ns, pg_conn):
    eng = users["engineer"]
    base = {"connection": pg_conn["name"], "table": "public.orders", "target_table": "x"}
    for bad in (
        {**base, "target_namespace": "slv_markets"},  # connectors only write Bronze
        {**base, "target_namespace": ns, "mode": "merge"},  # merge without keys
        {**base, "target_namespace": ns, "query": "DELETE FROM public.orders"},
    ):
        assert eng.c.post("/pipelines/ingest_sql/runs", json={"params": bad}).status_code == 422
    traversal = {"source": "landing/../warehouse/x.parquet", "target_namespace": ns, "target_table": "x"}
    assert eng.c.post("/pipelines/ingest_file/runs", json={"params": traversal}).status_code == 422
    assert users["viewer"].c.post("/pipelines/ingest_sql/runs", json={"params": base}).status_code == 403


def test_connection_in_use_by_schedule_cannot_be_deleted(users, suffix, ns, pg_conn):
    eng = users["engineer"]
    sc = eng.ok(
        "POST",
        "/schedules",
        json={
            "name": f"conn-guard-{suffix}",
            "pipeline": "ingest_sql",
            "cron": "0 3 1 1 *",
            "enabled": False,
            "params": {
                "connection": pg_conn["name"],
                "table": "public.orders",
                "target_namespace": ns,
                "target_table": "orders_sched",
            },
        },
    )
    try:
        assert eng.c.delete(f"/connections/{pg_conn['id']}").status_code == 409
    finally:
        eng.ok("DELETE", f"/schedules/{sc['id']}")


# ------------------------------------------------------------------------------------ REST source
@pytest.mark.parametrize(
    "table,path,records,paginator,options,query",
    [
        ("items_page", "v1/page/items", "data", "page_number", '{"total_path": "total_pages"}', '{"per_page": 40}'),
        ("items_cursor", "v1/cursor/items", "results", "cursor", '{"cursor_path": "next_cursor"}', '{"limit": 30}'),
        ("items_link", "v1/link/items", "$", "link_header", None, None),
        ("items_offset", "v1/offset/items", "items", "offset", '{"limit": 60, "total_path": "total"}', None),
    ],
)
def test_ingest_rest_paginators(users, ns, table, path, records, paginator, options, query):
    eng = users["engineer"]
    params = {
        "base_url": API_FIXTURE,
        "path": path,
        "records": records,
        "paginator": paginator,
        "paginator_options": options,
        "query_params": query,
        "target_namespace": ns,
        "target_table": table,
        "mode": "replace",
    }
    done = run(eng, "ingest_rest", params)
    assert done["steps"][0]["rows_out"] == 250
    rows = q(eng, f"SELECT count(*), count(DISTINCT id), min(id), max(id), sum(dims__w) FROM lakehouse.{ns}.{table}")
    assert rows[0] == [250, 250, 1, 250, sum(i % 17 for i in range(1, 251))]
    edges = eng.ok("GET", f"/catalog/tables/{ns}/{table}/lineage")["edges"]
    assert f"{API_FIXTURE}/{path}" in [e["source"] for e in edges]


def test_ingest_rest_with_secret_connection(users, suffix, ns):
    eng = users["engineer"]
    token = f"olh-fixture-{uuid.uuid4().hex}"
    conn = eng.ok(
        "POST",
        "/connections",
        json={
            "name": f"api-{suffix}",
            "kind": "http",
            "config": {"base_url": API_FIXTURE, "auth": {"type": "bearer"}, "test_path": "v1/auth/items"},
            "secret": token,
        },
    )
    assert token not in str(conn) and conn["has_secret"]
    assert eng.ok("POST", f"/connections/{conn['id']}/test")["ok"] is True
    params = {
        "connection": conn["name"],
        "path": "v1/auth/items",
        "records": "data",
        "paginator": "page_number",
        "query_params": '{"per_page": 100}',
        "target_namespace": ns,
        "target_table": "items_auth",
        "mode": "merge",
        "merge_keys": "id",
    }
    ok = run(eng, "ingest_rest", params)
    again = run(eng, "ingest_rest", params)
    assert "0 inserted, 250 updated" in again["steps"][0]["message"]
    assert q(eng, f"SELECT count(*) FROM lakehouse.{ns}.items_auth")[0][0] == 250

    # A wrong token fails the run; neither the error nor the logs reveal it.
    wrong = f"bad-token-{uuid.uuid4().hex}"
    eng.ok("PATCH", f"/connections/{conn['id']}", json={"secret": wrong})
    failed = run(eng, "ingest_rest", params, expect="failed")
    assert "401" in failed["error"] and wrong not in failed["error"]
    logs = all_logs(eng, [ok["id"], again["id"], failed["id"]])
    assert token not in logs and wrong not in logs and "401" in logs
    eng.ok("DELETE", f"/connections/{conn['id']}")


# ------------------------------------------------------------------------------------ files
def _csv(rows: range, extra: bool = False) -> bytes:
    head = "id,sku,qty,price" + (",discount" if extra else "")
    lines = [f"{i},sku-{i % 13},{i % 9 + 1},{i * 1.5:.2f}" + (f",{i % 4 * 0.05:.2f}" if extra else "") for i in rows]
    return ("\n".join([head, *lines]) + "\n").encode()


def test_landing_upload_rbac(users, suffix):
    files = {"file": ("x.csv", b"a\n1\n")}
    assert users["viewer"].c.post("/files/landing", files=files).status_code == 403
    assert users["analyst"].c.post("/files/landing", files=files).status_code == 403
    assert users["engineer"].c.post("/files/landing", files={"file": ("evil.sh", b"#!")}).status_code == 422


def test_ingest_files_from_landing_and_http(users, suffix, ns):
    eng = users["engineer"]
    folder = f"e2e_{suffix}"

    def upload(name: str, data: bytes) -> str:
        r = eng.c.post("/files/landing", files={"file": (name, data)}, data={"folder": folder})
        assert r.status_code == 201, r.text
        return r.json()["path"]

    p1 = upload("sales-part-1.csv", _csv(range(1, 61)))
    upload("sales-part-2.csv", _csv(range(61, 101)))
    assert p1 == f"landing/{folder}/sales-part-1.csv"
    listing = eng.ok("GET", "/files/landing", params={"folder": folder})
    assert [f["path"].rsplit("/", 1)[1] for f in listing] == ["sales-part-1.csv", "sales-part-2.csv"]

    target = {"target_namespace": ns, "target_table": "sales"}
    csv_run = run(eng, "ingest_file", {"source": f"landing/{folder}/sales-part-*.csv", **target})
    assert csv_run["steps"][0]["rows_out"] == 100
    expected_qty = sum(i % 9 + 1 for i in range(1, 101))
    assert q(eng, f"SELECT count(*), sum(qty) FROM lakehouse.{ns}.sales")[0] == [100, expected_qty]

    # A later delivery with an extra column: additive evolution + a schema-drift warning.
    upload("sales-v2.csv", _csv(range(101, 121), extra=True))
    v2 = run(eng, "ingest_file", {"source": f"landing/{folder}/sales-v2.csv", **target})
    assert v2["steps"][0]["rows_out"] == 20
    assert q(eng, f"SELECT count(*), count(discount) FROM lakehouse.{ns}.sales")[0] == [120, 20]
    quality = eng.ok("GET", f"/catalog/tables/{ns}/sales/quality")
    drift = [x for x in quality if x["check"] == "schema drift vs existing table" and x["run_id"] == v2["id"]]
    assert drift and drift[0]["status"] == "warning" and drift[0]["observed"] == "+discount"

    buf = io.BytesIO()
    pq.write_table(pa.table({"id": list(range(1, 41)), "region": ["eu", "us", "apac", "latam"] * 10}), buf)
    upload("regions.parquet", buf.getvalue())
    for _ in range(2):  # replace is idempotent
        run(
            eng,
            "ingest_file",
            {
                "source": f"landing/{folder}/regions.parquet",
                "target_namespace": ns,
                "target_table": "regions",
                "mode": "replace",
            },
        )
    assert q(eng, f"SELECT count(*), count(DISTINCT region) FROM lakehouse.{ns}.regions")[0] == [40, 4]
    edges = eng.ok("GET", f"/catalog/tables/{ns}/regions/lineage")["edges"]
    assert f"s3://lakehouse/landing/{folder}/regions.parquet" in [e["source"] for e in edges]

    http = run(
        eng,
        "ingest_file",
        {"source": f"{API_FIXTURE}/files/items.jsonl", "target_namespace": ns, "target_table": "items_file"},
    )
    assert http["steps"][0]["rows_out"] == 120
    assert q(eng, f"SELECT count(*), max(id), count(dims__w) FROM lakehouse.{ns}.items_file")[0] == [120, 120, 120]

    missing = run(eng, "ingest_file", {"source": f"landing/{folder}/nope.csv", **target}, expect="failed")
    assert "file not found" in missing["error"]


def test_connector_pipelines_are_listed(users):
    names = {p["name"]: p for p in users["viewer"].ok("GET", "/pipelines")}
    assert {"ingest_sql", "ingest_rest", "ingest_file"} <= names.keys()
    assert {x["name"] for x in names["ingest_sql"]["params"]} >= {"connection", "table", "query", "mode", "merge_keys"}
