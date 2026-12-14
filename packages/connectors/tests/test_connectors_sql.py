"""ingest_sql extraction through dlt's sql_database source against a local SQLite database."""

import os
import sqlite3

import pytest
import sqlalchemy as sa
from openlakehouse_connectors import pipelines
from openlakehouse_connectors.pipelines import ConnectorError, ingest_sql

STEP = ingest_sql.steps[0].fn


class SqliteConn:
    """Stands in for a ResolvedConnection (the real one only builds postgres/mysql URLs)."""

    kind, name, secret = "postgres", "local", "pw-unit-secret"

    def __init__(self, path):
        self.path = path

    def sqlalchemy_url(self):
        return sa.make_url(f"sqlite:///{self.path}")

    def connect_args(self):
        return {}

    def public_uri(self, suffix=""):
        return f"sqlite://local/{suffix}"


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "src.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer TEXT, amount REAL, updated_at TEXT)")
    c.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?)",
        [(i, f"c{i % 7}", i * 1.25, f"2024-01-01 00:{i // 60:02d}:{i % 60:02d}") for i in range(1, 301)],
    )
    c.commit()
    conn = SqliteConn(path)
    monkeypatch.setattr(pipelines, "resolve", lambda name: conn)
    monkeypatch.setattr("openlakehouse_connectors.sql.engine_for", lambda cn: sa.create_engine(cn.sqlalchemy_url()))
    return c


def _run(make_ctx, run_id="r1", **given):
    p = ingest_sql.resolve_params(
        {"connection": "local", "target_namespace": "brz_db", "target_table": "orders", **given}
    )
    ctx = make_ctx(p, run_id=run_id)
    return STEP(ctx), ctx


def _count(catalog):
    return catalog.load_table("brz_db.orders").scan().to_arrow().num_rows


def test_incremental_append_reads_only_new_rows(make_ctx, catalog, source):
    out, ctx = _run(make_ctx, table="orders", incremental_column="id", chunk_size=64)
    assert out.rows_in == 300 and _count(catalog) == 300
    assert catalog.load_table("brz_db.orders").properties["olh.watermark.id"] == "300"
    out, _ = _run(make_ctx, run_id="r2", table="orders", incremental_column="id")
    assert out.rows_in == 0 and _count(catalog) == 300
    source.executemany(
        "INSERT INTO orders VALUES (?, 'new', 1.0, '2024-02-01 00:00:00')", [(i,) for i in range(301, 351)]
    )
    source.commit()
    out, _ = _run(make_ctx, run_id="r3", table="orders", incremental_column="id")
    assert out.rows_in == 50 and _count(catalog) == 350
    assert ctx.edges[0] == (["sqlite://local/orders"], ["brz_db.orders"])


def test_query_mode_with_merge_and_watermark(make_ctx, catalog, source):
    q = "SELECT id, customer, amount, updated_at FROM orders WHERE id <= 100"
    _run(make_ctx, query=q, mode="merge", merge_keys="id", incremental_column="updated_at")
    source.execute("UPDATE orders SET amount = 999.5, updated_at = '2024-03-01 00:00:00' WHERE id = 7")
    source.commit()
    out, _ = _run(make_ctx, run_id="r2", query=q, mode="merge", merge_keys="id", incremental_column="updated_at")
    assert out.rows_in == 1 and "0 inserted, 1 updated" in out.message
    rows = [r for r in catalog.load_table("brz_db.orders").scan().to_arrow().to_pylist() if r["id"] == 7]
    assert len(rows) == 1 and rows[0]["amount"] == 999.5 and _count(catalog) == 100


def test_unknown_incremental_column_fails_cleanly(make_ctx, source):
    with pytest.raises(ConnectorError, match="incremental_column 'nope'"):
        _run(make_ctx, table="orders", incremental_column="nope")


MYSQL = os.environ.get("OLH_CONNECTORS_TEST_MYSQL")  # host:port of infra/compose fixture "mysql", seeded


@pytest.mark.skipif(not MYSQL, reason="set OLH_CONNECTORS_TEST_MYSQL=host:port to test against a real MySQL")
def test_real_mysql_append_incremental_and_merge(make_ctx, catalog, monkeypatch):
    """The same step against MySQL 8.4 (fixtures/mysql-init.sql): types, watermark and merge round trips."""
    import datetime as dt

    import pymysql
    from openlakehouse.connections import ResolvedConnection

    host, port = MYSQL.rsplit(":", 1)
    conn = ResolvedConnection(
        "my",
        "mysql",
        {"host": host, "port": int(port), "database": "olh_demo", "username": "olh_reader"},
        "olh-e2e-mysql-reader-not-for-production",  # pragma: allowlist secret
    )
    monkeypatch.setattr(pipelines, "resolve", lambda name: conn)
    root = pymysql.connect(
        host=host,
        port=int(port),
        user="root",
        password="olh-e2e-mysql-root-not-for-production",  # noqa: S106  # pragma: allowlist secret
        database="olh_demo",
        autocommit=True,
    )
    with root.cursor() as cur:
        cur.execute("DELETE FROM orders WHERE id > 300")
    out, ctx = _run(make_ctx, table="olh_demo.orders", incremental_column="id", chunk_size=100)
    assert out.rows_in == 300
    tbl = catalog.load_table("brz_db.orders")
    types = {f.name: str(f.field_type) for f in tbl.schema().fields}
    assert types["amount"] == "decimal(10, 2)" and types["ordered_on"] == "date" and types["updated_at"] == "timestamp"
    row = tbl.scan(row_filter="id == 10").to_arrow().to_pylist()[0]
    assert str(row["amount"]) == "8.00" and row["is_gift"] == 1 and row["ordered_on"] == dt.date(2024, 1, 11)
    assert ctx.edges[0] == ([f"mysql://{host}:{port}/olh_demo/olh_demo.orders"], ["brz_db.orders"])
    with root.cursor() as cur:
        cur.execute("INSERT INTO orders VALUES (301, 'late', 5.00, 'new', 0, '2024-03-01', NOW(6))")
    out, _ = _run(make_ctx, run_id="r2", table="olh_demo.orders", incremental_column="id")
    assert out.rows_in == 1
    q = "SELECT id, amount, status, updated_at FROM olh_demo.orders"
    merge = {
        "query": q,
        "target_table": "merged",
        "mode": "merge",
        "merge_keys": "id",
        "incremental_column": "updated_at",
    }
    out, _ = _run(make_ctx, run_id="r3", **merge)
    assert out.rows_out == 301
    with root.cursor() as cur:
        cur.execute("UPDATE orders SET amount = 999.99, updated_at = NOW(6) + INTERVAL 1 DAY WHERE id = 7")
    out, _ = _run(make_ctx, run_id="r4", **merge)
    assert out.rows_in == 1 and "0 inserted, 1 updated" in out.message
    with root.cursor() as cur:
        cur.execute("DELETE FROM orders WHERE id > 300")
        cur.execute("UPDATE orders SET amount = 5.90, updated_at = '2024-01-01 00:07:00' WHERE id = 7")  # as seeded
    root.close()
