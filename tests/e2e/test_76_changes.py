"""Following a PostgreSQL table (ADR-0200) against a real database with a log (fixture ``olh-postgres-source``).

The copy in Bronze stays equal to the source through new, changed and deleted rows, by an account that may read the
table and the log and nothing else.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from psycopg import sql

HOST = os.environ.get("OLH_E2E_PG_SOURCE_HOST", "olh-postgres-source")
PORT = int(os.environ.get("OLH_E2E_PG_SOURCE_PORT", "5432"))
ROOT_PW = "olh-e2e-postgres-not-for-production"  # pragma: allowlist secret


def q(api, query: str) -> list:
    return api.ok("POST", "/sql/execute", json={"sql": query})["rows"]


def run(api, params: dict, expect: str = "succeeded") -> dict:
    started = api.ok("POST", "/pipelines/ingest_changes/runs", json={"params": params})
    done = api.wait_run(started["id"], timeout=300)
    assert done["status"] == expect, done["error"]
    return done


@pytest.fixture(scope="module")
def source(suffix):
    password = f"fl-{uuid.uuid4().hex}"
    con = psycopg.connect(host=HOST, port=PORT, user="postgres", password=ROOT_PW, dbname="postgres", autocommit=True)
    role = f"follower_{suffix}"
    con.execute(
        sql.SQL("CREATE ROLE {} LOGIN REPLICATION PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
    )
    con.execute("DROP TABLE IF EXISTS stock")
    con.execute("CREATE TABLE stock (shop text, item int, pieces int, price numeric(8,2), PRIMARY KEY (shop, item))")
    con.execute("INSERT INTO stock SELECT 's' || i % 3, i, i * 2, i / 4.0 FROM generate_series(1, 200) i")
    con.execute(sql.SQL("GRANT SELECT ON stock TO {}").format(sql.Identifier(role)))
    yield {"con": con, "role": role, "password": password}
    con.execute("SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE NOT active")
    con.execute("DROP TABLE stock")
    con.execute("DROP PUBLICATION IF EXISTS openlakehouse")
    con.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
    con.close()


def test_bronze_stays_equal_to_the_source(users, suffix, source):
    eng, con = users["engineer"], source["con"]
    config = {"host": HOST, "port": PORT, "database": "postgres", "username": source["role"]}
    conn = eng.ok(
        "POST",
        "/connections",
        json={"name": f"follow-{suffix}", "kind": "postgres", "config": config, "secret": source["password"]},
    )
    ns = f"brz_e2e_changes_{suffix}"
    params = {"connection": conn["name"], "table": "stock", "target_namespace": ns, "target_table": "stock"}

    def same() -> int:
        ours = q(eng, f"SELECT shop, item, pieces, price::VARCHAR FROM lakehouse.{ns}.stock ORDER BY item, shop")
        rows = con.execute("SELECT shop, item, pieces, price::text FROM stock ORDER BY item, shop").fetchall()
        assert ours == [list(r) for r in rows]
        return len(ours)

    # Without the owner's part, the run says what to do, and leaves nothing behind in the database.
    failed = run(eng, params, expect="failed")
    assert "CREATE PUBLICATION openlakehouse FOR TABLE public.stock" in failed["error"]
    assert con.execute("SELECT count(*) FROM pg_replication_slots").fetchone()[0] == 0
    con.execute("CREATE PUBLICATION openlakehouse FOR TABLE stock")

    first = run(eng, params)
    assert first["steps"][0]["message"] == "copied the whole table: 200 rows" and same() == 200
    con.execute("UPDATE stock SET pieces = 0 WHERE item <= 10")
    con.execute("UPDATE stock SET shop = 's9' WHERE item = 11")
    con.execute("DELETE FROM stock WHERE item > 180")
    con.execute("INSERT INTO stock VALUES ('s1', 500, 1, 9.99)")
    second = run(eng, params)
    assert second["steps"][0]["message"] == "12 rows changed or new, 21 deleted" and same() == 181
    assert run(eng, params)["steps"][0]["message"] == "no changes"

    # The table before the changes is still there.
    before = eng.ok("GET", f"/catalog/tables/{ns}/stock")["snapshots"]
    assert len(before) >= 2
    logs = "\n".join(e["message"] for e in eng.ok("GET", f"/pipelines/runs/{second['id']}/logs"))
    assert source["password"] not in logs + str(second)

    stopped = run(eng, {**params, "stop": True})
    assert "stopped following" in stopped["steps"][0]["message"] and same() == 181
    assert con.execute("SELECT count(*) FROM pg_replication_slots").fetchone()[0] == 0
    eng.ok("DELETE", f"/connections/{conn['id']}")
