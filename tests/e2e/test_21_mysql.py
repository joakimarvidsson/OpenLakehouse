"""SQL connector against a real MySQL 8.4 source (fixture service ``olh-mysql``, started by scripts/test-e2e.sh).

Same guarantees as the Postgres suite in test_05_connectors.py: append with an incremental watermark, merge on a
key from a query, MySQL types land in Bronze with the right Arrow types, the platform reads with a SELECT-only
account and its secret never appears in responses or logs.
"""

from __future__ import annotations

import os

import pymysql
import pytest

MYSQL_HOST = os.environ.get("OLH_E2E_MYSQL_HOST", "olh-mysql")
DB = "olh_demo"
# Fixture credentials from infra/compose/docker-compose.test.yml and fixtures/mysql-init.sql (test-only values).
ROOT_PW = "olh-e2e-mysql-root-not-for-production"  # pragma: allowlist secret
READER, READER_PW = "olh_reader", "olh-e2e-mysql-reader-not-for-production"  # pragma: allowlist secret
SOURCE = f"mysql://{MYSQL_HOST}:3306/{DB}/{DB}.orders"


def q(api, query: str) -> list:
    return api.ok("POST", "/sql/execute", json={"sql": query})["rows"]


def run(api, pipeline: str, params: dict) -> dict:
    started = api.ok("POST", f"/pipelines/{pipeline}/runs", json={"params": params})
    done = api.wait_run(started["id"], timeout=300)
    if done["status"] != "succeeded":
        logs = "\n".join(e["message"] for e in api.ok("GET", f"/pipelines/runs/{started['id']}/logs"))
        raise AssertionError(f"{pipeline} run {done['status']}: {done['error']}\n{logs}")
    return done


def all_logs(api, run_ids: list[str]) -> str:
    return "\n".join(e["message"] for r in run_ids for e in api.ok("GET", f"/pipelines/runs/{r}/logs"))


def admin(statements: list[str]) -> None:
    con = pymysql.connect(host=MYSQL_HOST, user="root", password=ROOT_PW, database=DB, autocommit=True)
    try:
        with con.cursor() as cur:
            for s in statements:
                cur.execute(s)
    finally:
        con.close()


@pytest.fixture(scope="module")
def source():
    """Reset the 300-row source table (the suite may run more than once against one fixture stack)."""
    admin(
        [
            "DROP TABLE IF EXISTS orders",
            """CREATE TABLE orders (id INT PRIMARY KEY, customer VARCHAR(32) NOT NULL, amount DECIMAL(10, 2) NOT NULL,
                   status VARCHAR(16) NOT NULL, is_gift TINYINT(1) NOT NULL, ordered_on DATE NOT NULL,
                   updated_at DATETIME(6) NOT NULL)""",
            """INSERT INTO orders
               WITH RECURSIVE seq (i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM seq WHERE i < 300)
               SELECT i, CONCAT('cust-', i % 37), ROUND((i * 7 % 1000) / 10.0 + 1, 2),
                      ELT(1 + i % 3, 'new', 'paid', 'shipped'), i % 5 = 0, DATE_ADD('2024-01-01', INTERVAL i % 60 DAY),
                      TIMESTAMPADD(MINUTE, i, '2024-01-01 00:00:00')
               FROM seq""",
            f"GRANT SELECT ON {DB}.orders TO '{READER}'@'%'",
        ]
    )


@pytest.fixture(scope="module")
def conn(users, suffix, source) -> dict:
    body = {
        "name": f"mysql-demo-{suffix}",
        "kind": "mysql",
        "description": "Synthetic MySQL source (test fixture)",
        "config": {"host": MYSQL_HOST, "port": 3306, "database": DB, "username": READER},
        "secret": READER_PW,
    }
    r = users["engineer"].c.post("/connections", json=body)
    assert r.status_code == 201, r.text
    assert READER_PW not in r.text
    return r.json()


@pytest.fixture(scope="module")
def ns(suffix) -> str:
    return f"brz_e2e_mysql_{suffix}"


def test_connection_test_reaches_mysql(users, conn):
    res = users["engineer"].ok("POST", f"/connections/{conn['id']}/test")
    assert res["ok"] is True, res
    assert READER_PW not in str(res)


def test_append_then_incremental(users, ns, conn):
    eng = users["engineer"]
    params = {
        "connection": conn["name"],
        "table": f"{DB}.orders",
        "target_namespace": ns,
        "target_table": "orders",
        "incremental_column": "id",
    }
    first = run(eng, "ingest_sql", params)
    assert first["steps"][0]["rows_in"] == 300 and first["steps"][0]["rows_out"] == 300
    assert q(eng, f"SELECT count(*), count(DISTINCT id), max(id) FROM lakehouse.{ns}.orders")[0] == [300, 300, 300]

    admin(
        [
            """INSERT INTO orders
               WITH RECURSIVE seq (i) AS (SELECT 301 UNION ALL SELECT i + 1 FROM seq WHERE i < 350)
               SELECT i, 'late', 5.00, 'new', 0, '2024-03-01', NOW(6) FROM seq"""
        ]
    )
    second = run(eng, "ingest_sql", params)
    assert second["steps"][0]["rows_in"] == 50
    assert q(eng, f"SELECT count(*), count(DISTINCT id), count(DISTINCT _batch_id) FROM lakehouse.{ns}.orders")[0] == [
        350,
        350,
        2,
    ]
    third = run(eng, "ingest_sql", params)
    assert third["steps"][0]["rows_in"] == 0

    # MySQL types arrive as the matching Iceberg types, with exact values.
    detail = eng.ok("GET", f"/catalog/tables/{ns}/orders")
    types = {c["name"]: c["type"] for c in detail["schema"]}
    assert types["amount"].startswith("decimal(10") and types["ordered_on"] == "date"
    assert types["updated_at"].startswith("timestamp") and types["id"] in ("long", "int")
    row = q(
        eng,
        f"SELECT CAST(amount AS VARCHAR), is_gift, CAST(ordered_on AS VARCHAR) FROM lakehouse.{ns}.orders "
        "WHERE id = 10",
    )[0]
    assert row == ["8.00", 1, "2024-01-11"]
    assert detail["properties"]["olh.watermark.id"] == "350"
    assert q(eng, f"SELECT DISTINCT _source FROM lakehouse.{ns}.orders") == [[SOURCE]]
    lineage = eng.ok("GET", f"/catalog/tables/{ns}/orders/lineage")
    assert SOURCE in [e["source"] for e in lineage["edges"]]
    assert READER_PW not in all_logs(eng, [first["id"], second["id"], third["id"]])


def test_merge_from_a_query(users, ns, conn):
    eng = users["engineer"]
    params = {
        "connection": conn["name"],
        "query": f"SELECT id, customer, amount, status, updated_at FROM {DB}.orders",
        "target_namespace": ns,
        "target_table": "orders_merged",
        "mode": "merge",
        "merge_keys": "id",
        "incremental_column": "updated_at",
    }
    first = run(eng, "ingest_sql", params)
    total = first["steps"][0]["rows_out"]
    assert total >= 300
    admin(["UPDATE orders SET amount = 999.99, status = 'refunded', updated_at = NOW(6) + INTERVAL 1 DAY WHERE id = 7"])
    second = run(eng, "ingest_sql", params)
    assert second["steps"][0]["rows_in"] == 1
    assert "0 inserted, 1 updated" in second["steps"][0]["message"]
    rows = q(
        eng, f"SELECT count(*), max(CAST(amount AS DOUBLE)), max(status) FROM lakehouse.{ns}.orders_merged WHERE id = 7"
    )
    assert rows[0] == [1, 999.99, "refunded"]
    assert q(eng, f"SELECT count(*), count(DISTINCT id) FROM lakehouse.{ns}.orders_merged")[0] == [total, total]


def test_the_platform_account_cannot_write(conn):
    con = pymysql.connect(host=MYSQL_HOST, user=READER, password=READER_PW, database=DB)
    try:
        with con.cursor() as cur, pytest.raises(pymysql.err.OperationalError, match="denied"):
            cur.execute("DELETE FROM orders WHERE id = 1")
    finally:
        con.close()
