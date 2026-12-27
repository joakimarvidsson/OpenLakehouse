"""Cross-engine read/write compatibility on one set of Polaris/Iceberg tables (ADR-0018).

Engines: DuckDB (through the API), Trino (through the API and directly), Spark (Spark Connect) and
PyIceberg. Every engine reads what the others committed, time travel by snapshot id agrees, and the
security boundaries hold below the API: Polaris rejects writes made through read-only principals no
matter which engine sends them.

Skipped unless ``OLH_E2E_PROFILE=full`` (``OLH_ACC_PROFILE=full scripts/acceptance.sh`` sets it).
"""

from __future__ import annotations

import contextlib
import functools
import os
import ssl
import tempfile
import threading
import time
import uuid
from collections import namedtuple
from pathlib import Path

import grpc
import httpx
import pyarrow as pa
import pytest
import trino
from pyiceberg.catalog import load_catalog

from .conftest import POLARIS
from .test_02_security import REALM, _token

pytestmark = pytest.mark.skipif(os.environ.get("OLH_E2E_PROFILE") != "full", reason="full profile only")

TRINO = os.environ.get("OLH_E2E_TRINO", "https://trino:8443")
TRINO_HTTP = os.environ.get("OLH_E2E_TRINO_HTTP", "http://trino:8080")
SPARK = os.environ.get("OLH_E2E_SPARK", "sc://spark:15002")
NS = "brz_engines"
GOLD = "lakehouse.gld_markets.fct_daily_features"
PARAMS = {"symbols": 12, "start_date": "2024-01-01", "end_date": "2024-03-31"}
state: dict = {}


# --- helpers ---------------------------------------------------------------------------------------


def run_sql(api, sql: str, engine: str = "duckdb", limit: int = 1000) -> dict:
    return api.ok("POST", "/sql/execute", json={"sql": sql, "engine": engine, "limit": limit})


def rows(api, sql: str, engine: str = "duckdb") -> list[list]:
    return run_sql(api, sql, engine)["rows"]


@functools.cache
def trino_cert() -> str:
    """Trino's self-signed certificate (trust on first use; the API reads it from the secrets volume)."""
    host, port = TRINO.split("://", 1)[1].split(":")
    path = Path(tempfile.gettempdir()) / f"olh-trino-{uuid.uuid4().hex}.pem"
    path.write_text(ssl.get_server_certificate((host, int(port))))
    return str(path)


def trino_direct(user: str, password: str, sql: str, catalog: str = "lakehouse") -> list[list]:
    """Talk to Trino without the API (as the API's service users), to test what Trino/Polaris enforce."""
    host, port = TRINO.split("://", 1)[1].split(":")
    conn = trino.dbapi.connect(
        host=host,
        port=int(port),
        http_scheme="https",
        verify=trino_cert(),
        user=user,
        auth=trino.auth.BasicAuthentication(user, password),
        catalog=catalog,
        max_attempts=1,
    )
    try:
        cur = conn.cursor()
        cur.execute(sql)
        return cur.fetchall()
    finally:
        conn.close()


_Details = namedtuple("_Details", ["method", "timeout", "metadata", "credentials", "wait_for_ready", "compression"])


class _Bearer(
    grpc.UnaryUnaryClientInterceptor,
    grpc.UnaryStreamClientInterceptor,
    grpc.StreamUnaryClientInterceptor,
    grpc.StreamStreamClientInterceptor,
):
    """Adds Spark Connect's pre-shared bearer token to every call."""

    def __init__(self, token: str) -> None:
        self.md = ("authorization", f"Bearer {token}")

    def _d(self, d):
        return _Details(
            d.method, d.timeout, [*(d.metadata or []), self.md], d.credentials, d.wait_for_ready, d.compression
        )

    def intercept_unary_unary(self, cont, d, req):
        return cont(self._d(d), req)

    def intercept_unary_stream(self, cont, d, req):
        return cont(self._d(d), req)

    def intercept_stream_unary(self, cont, d, it):
        return cont(self._d(d), it)

    def intercept_stream_stream(self, cont, d, it):
        return cont(self._d(d), it)


def spark_session(token: str | None):
    """Spark Connect session over plaintext gRPC on the platform network (the stock client only sends a
    token over TLS or to localhost; TLS termination is M6)."""
    from pyspark.sql.connect.client import DefaultChannelBuilder
    from pyspark.sql.connect.session import SparkSession

    class Builder(DefaultChannelBuilder):
        @property
        def secure(self) -> bool:
            return False

        @property
        def token(self):
            return None

        def toChannel(self):
            ch = grpc.insecure_channel(self.endpoint, options=self._channel_options)
            extra = [_Bearer(token)] if token else []
            return grpc.intercept_channel(ch, *extra, *self._interceptors)

    b = Builder(f"{SPARK}/;user_id=e2e;session_id={uuid.uuid4()}")
    return SparkSession.builder.channelBuilder(b).create()


@pytest.fixture(scope="module")
def spark():
    s = spark_session(os.environ["OLH_SPARK_CONNECT_TOKEN"])
    yield s
    s.stop()


def spark_rows(spark, sql: str) -> list[list]:
    return [list(r) for r in spark.sql(sql).collect()]


@contextlib.contextmanager
def polaris_principal(principal_role: str):
    """Temporary Polaris principal holding exactly one of the platform's principal roles."""
    root = {
        "Authorization": "Bearer " + _token(os.environ["OLH_POLARIS_ROOT_ID"], os.environ["OLH_POLARIS_ROOT_SECRET"]),
        **REALM,
    }
    name = f"e2e_{principal_role}_{uuid.uuid4().hex[:8]}"
    m = f"{POLARIS}/api/management/v1"
    r = httpx.post(f"{m}/principals", headers=root, json={"principal": {"name": name}})
    r.raise_for_status()
    creds = r.json()["credentials"]
    try:
        httpx.put(
            f"{m}/principals/{name}/principal-roles", headers=root, json={"principalRole": {"name": principal_role}}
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


@pytest.fixture(scope="module", autouse=True)
def lakehouse_ready(users, spark):
    """Gold exists (the slice suite builds it; build it here when this module runs alone) and the
    namespace for engine-written tables exists (created by Spark through its writer catalog)."""
    if users["analyst"].get("/catalog/tables/gld_markets/fct_daily_features").status_code != 200:
        eng = users["engineer"]
        run = eng.wait_run(eng.ok("POST", "/pipelines/markets_medallion/runs", json={"params": PARAMS})["id"])
        assert run["status"] == "succeeded", run["error"]
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS lakehouse_rw.{NS}")
    for t in ("spark_written", "trino_written", "duckdb_written"):
        spark.sql(f"DROP TABLE IF EXISTS lakehouse_rw.{NS}.{t} PURGE")


# --- (a) Trino reads what the pipelines wrote, exactly like DuckDB ---------------------------------


def test_trino_is_listed_and_reads_gold_like_duckdb(users):
    a = users["analyst"]
    engines = {e["name"]: e for e in a.ok("GET", "/sql/engines")}
    assert engines["duckdb"]["available"] is True
    assert engines["trino"]["available"] is True, engines["trino"]
    assert engines["trino"]["version"] == os.environ["OLH_E2E_TRINO_VERSION"]

    duck = rows(
        a,
        f"""SELECT symbol, count(*), count(DISTINCT trade_date), min(trade_date)::VARCHAR, max(trade_date)::VARCHAR,
                   round(sum(ret_1d), 6), round(sum(vol_20d), 6), sum(CASE WHEN ret_1d IS NULL THEN 1 ELSE 0 END)
            FROM {GOLD} GROUP BY symbol ORDER BY symbol""",
    )
    res = run_sql(
        a,
        f"""SELECT symbol, count(*), count(DISTINCT trade_date), CAST(min(trade_date) AS varchar),
                   CAST(max(trade_date) AS varchar), round(sum(ret_1d), 6), round(sum(vol_20d), 6),
                   sum(CASE WHEN ret_1d IS NULL THEN 1 ELSE 0 END)
            FROM {GOLD} GROUP BY symbol ORDER BY symbol""",
        engine="trino",
    )
    tri = res["rows"]
    assert res["engine"] == "trino" and res["statement_type"] == "select"
    assert len(tri) == len(duck) > 0
    for d, t in zip(duck, tri, strict=True):
        assert t[:5] == d[:5] and t[7] == d[7], (d, t)  # symbol, counts, date range, null count: exact
        # sums of doubles, rounded to 6 places; summation order may differ by one unit in the last place
        assert t[5] == pytest.approx(d[5], abs=1.01e-6) and t[6] == pytest.approx(d[6], abs=1.01e-6), (d, t)
    total_d = rows(a, f"SELECT count(*), round(sum(ret_1d), 4) FROM {GOLD}")[0]
    total_t = rows(a, f"SELECT count(*), round(sum(ret_1d), 4) FROM {GOLD}", "trino")[0]
    assert total_t[0] == total_d[0] and total_t[1] == pytest.approx(total_d[1], abs=1e-4)

    # same response shape for both engines, and history records the engine
    duck_res = run_sql(a, f"SELECT count(*) FROM {GOLD}")
    assert set(res) == set(duck_res)
    hist = a.ok("GET", "/sql/history", params={"limit": 5})
    assert {h["engine"] for h in hist} == {"duckdb", "trino"}


# --- (b) Spark writes; DuckDB and Trino read identical rows ----------------------------------------

SPARK_ROWS = [
    [1, "AAA", 10.5, "2024-01-02", None],
    [2, "BBB", 20.25, "2024-01-02", None],
    [3, "CCC", 30.0, "2024-01-03", None],
    [4, "AAA", 11.0, "2024-01-04", None],
    [5, "BBB", 19.75, "2024-01-04", None],
    [6, "DDD", 7.125, "2024-01-05", "added after schema evolution"],
]


def test_spark_writes_duckdb_and_trino_read(spark, users):
    t = f"lakehouse_rw.{NS}.spark_written"
    spark.sql(f"CREATE TABLE {t} (id BIGINT, symbol STRING, px DOUBLE, d DATE) USING iceberg")
    spark.sql(
        f"INSERT INTO {t} VALUES (1, 'AAA', 10.5, DATE '2024-01-02'), (2, 'BBB', 20.25, DATE '2024-01-02'), "
        "(3, 'CCC', 30.0, DATE '2024-01-03')"
    )
    spark.sql(f"INSERT INTO {t} VALUES (4, 'AAA', 11.0, DATE '2024-01-04'), (5, 'BBB', 19.75, DATE '2024-01-04')")
    spark.sql(f"ALTER TABLE {t} ADD COLUMN note STRING")  # schema evolution
    spark.sql(f"INSERT INTO {t} VALUES (6, 'DDD', 7.125, DATE '2024-01-05', 'added after schema evolution')")

    q = "SELECT id, symbol, px, {d}, note FROM lakehouse.{ns}.spark_written ORDER BY id"
    sp = spark_rows(spark, q.format(d="CAST(d AS STRING)", ns=NS))
    duck = rows(users["analyst"], q.format(d="d::VARCHAR", ns=NS))
    tri = rows(users["analyst"], q.format(d="CAST(d AS varchar)", ns=NS), "trino")
    assert sp == SPARK_ROWS
    assert duck == SPARK_ROWS
    assert tri == SPARK_ROWS

    detail = users["analyst"].ok("GET", f"/catalog/tables/{NS}/spark_written")
    assert detail["format_version"] == 2
    assert detail["properties"].get("write.delete.mode") == "merge-on-read"
    assert [c["name"] for c in detail["schema"]] == ["id", "symbol", "px", "d", "note"]
    snaps = spark_rows(spark, f"SELECT snapshot_id FROM lakehouse.{NS}.spark_written.snapshots ORDER BY committed_at")
    assert len(snaps) == 3
    state["spark_snapshots"] = [s[0] for s in snaps]


# --- (c) Trino writes (CTAS + INSERT through the writer catalog); Spark and DuckDB read -----------


def test_trino_writes_spark_and_duckdb_read(spark, users):
    eng = users["engineer"]
    ctas = run_sql(
        eng,
        f"""CREATE TABLE lakehouse.{NS}.trino_written WITH (format_version = 2) AS
            SELECT symbol, count(*) AS days, round(sum(ret_1d), 6) AS sum_ret, min(trade_date) AS first_day
            FROM {GOLD} GROUP BY symbol""",
        engine="trino",
    )
    assert ctas["statement_type"] == "create" and ctas["rows"][0][0] > 0
    ins = run_sql(eng, f"INSERT INTO lakehouse.{NS}.trino_written VALUES ('ZZZ', 1, 0.5, DATE '2024-01-01')", "trino")
    assert ins["statement_type"] == "insert" and ins["rows"] == [[1]]

    q = "SELECT symbol, days, sum_ret, {d} FROM lakehouse.{ns}.trino_written ORDER BY symbol"
    sp = spark_rows(spark, q.format(d="CAST(first_day AS STRING)", ns=NS))
    duck = rows(users["analyst"], q.format(d="first_day::VARCHAR", ns=NS))
    tri = rows(users["analyst"], q.format(d="CAST(first_day AS varchar)", ns=NS), "trino")
    assert sp == duck == tri
    assert len(sp) == ctas["rows"][0][0] + 1 and sp[-1] == ["ZZZ", 1, 0.5, "2024-01-01"]
    assert users["analyst"].ok("GET", f"/catalog/tables/{NS}/trino_written")["format_version"] == 2

    writes = [e for e in users["admin"].ok("GET", "/audit", params={"limit": 200}) if e["action"] == "sql.write"]
    assert any(e["resource"].startswith("[trino] CREATE TABLE") and e["outcome"] == "allowed" for e in writes)


# --- (d) DuckDB and PyIceberg write; Spark (and Trino) read ----------------------------------------


def test_duckdb_and_pyiceberg_writes_spark_reads(spark, users):
    eng = users["engineer"]
    run_sql(eng, f"CREATE TABLE lakehouse.{NS}.duckdb_written (id BIGINT, label VARCHAR, amount DOUBLE)")
    run_sql(eng, f"INSERT INTO lakehouse.{NS}.duckdb_written VALUES (1, 'duck-a', 1.25), (2, 'duck-b', 2.5)")
    with polaris_principal("olh_writers") as cat:
        tbl = cat.load_table(f"{NS}.duckdb_written")
        tbl.append(
            pa.table(
                {"id": pa.array([3], pa.int64()), "label": ["pyiceberg"], "amount": pa.array([3.75], pa.float64())}
            )
        )
    expected = [[1, "duck-a", 1.25], [2, "duck-b", 2.5], [3, "pyiceberg", 3.75]]
    q = f"SELECT id, label, amount FROM lakehouse.{NS}.duckdb_written ORDER BY id"
    assert spark_rows(spark, q) == expected
    assert rows(users["analyst"], q, "trino") == expected
    assert rows(users["analyst"], q) == expected


# --- (e) time travel by snapshot id agrees across engines ------------------------------------------


def test_time_travel_by_snapshot_id_agrees(spark, users):
    snaps = state.get("spark_snapshots")
    if not snaps:
        pytest.skip("needs test_spark_writes_duckdb_and_trino_read")
    a = users["analyst"]
    api_snaps = [s["snapshot_id"] for s in a.ok("GET", f"/catalog/tables/{NS}/spark_written")["snapshots"]]
    trino_snaps = [
        r[0]
        for r in rows(
            a, f'SELECT snapshot_id FROM lakehouse.{NS}."spark_written$snapshots" ORDER BY committed_at', "trino"
        )
    ]
    assert trino_snaps == snaps and sorted(int(s) for s in api_snaps) == sorted(snaps)
    expected = [(3, 60.75), (5, 91.5), (6, 98.625)]
    for sid, (n, total) in zip(snaps, expected, strict=True):
        t = f"lakehouse.{NS}.spark_written"
        sp = spark_rows(spark, f"SELECT count(*), sum(px) FROM {t} VERSION AS OF {sid}")[0]
        duck = rows(a, f"SELECT count(*), sum(px) FROM {t} AT (VERSION => {sid})")[0]
        tri = rows(a, f"SELECT count(*), sum(px) FROM {t} FOR VERSION AS OF {sid}", "trino")[0]
        assert sp == duck == tri == [n, total], (sid, sp, duck, tri)


# --- (f) security below and through the API --------------------------------------------------------


def test_polaris_rejects_writes_through_trino_read_only_catalog(users):
    """Trino's access control lets olh_rw use the `lakehouse` catalog, so these statements reach Iceberg:
    they fail in the catalog/storage layer (Polaris principal olh_trino_reader and its read-only vended
    credentials), not in Trino's access control. The same statements through `lakehouse_rw` (writer
    principal, same Trino user) succeed in the other tests, so the principal is the only difference."""
    pw = os.environ["OLH_TRINO_RW_PASSWORD"]
    a = users["analyst"]
    t = f"lakehouse.{NS}.trino_written"
    before = a.ok("GET", f"/catalog/tables/{NS}/trino_written")
    # Polaris' own message reaches the client for a metadata commit:
    with pytest.raises(trino.exceptions.TrinoQueryError) as e:
        trino_direct("olh_rw", pw, f"ALTER TABLE {t} ADD COLUMN pwned INTEGER")
    assert e.value.error_name == "ICEBERG_COMMIT_ERROR", str(e.value)
    assert "Forbidden: Principal 'olh_trino_reader'" in e.value.message and "not authorized" in e.value.message
    # For these Trino reports the connector-level failure; Polaris logs "not authorized for op ..." (create,
    # namespace, drop) and the vended credentials are read-only (data files of an INSERT/DELETE).
    for sql in (
        f"CREATE TABLE lakehouse.{NS}.must_not_exist AS SELECT 1 AS a",
        f"CREATE TABLE lakehouse.{NS}.must_not_exist (a INTEGER)",
        "CREATE SCHEMA lakehouse.brz_must_not_exist",
        f"INSERT INTO {t} VALUES ('XXX', 1, 0.0, DATE '2024-01-01')",
        f"DELETE FROM {t} WHERE symbol = 'ZZZ'",
        f"DROP TABLE {t}",
    ):
        with pytest.raises(trino.exceptions.TrinoQueryError) as e:
            trino_direct("olh_rw", pw, sql)
        assert e.value.error_name != "PERMISSION_DENIED", (sql, str(e.value))  # not Trino's access control
        assert e.value.error_type == "EXTERNAL" and e.value.error_name.startswith(("ICEBERG_", "HIVE_")), (
            sql,
            str(e.value),
        )
    after = a.ok("GET", f"/catalog/tables/{NS}/trino_written")
    assert after["current_snapshot_id"] == before["current_snapshot_id"]
    assert [c["name"] for c in after["schema"]] == [c["name"] for c in before["schema"]]
    assert a.get(f"/catalog/tables/{NS}/must_not_exist").status_code == 404
    assert "brz_must_not_exist" not in {n["name"] for n in a.ok("GET", "/catalog/namespaces")}


def test_spark_read_only_catalog_rejected_by_polaris(spark):
    with pytest.raises(Exception, match="(?i)forbidden|not authorized") as e:
        spark.sql(f"CREATE TABLE lakehouse.{NS}.spark_must_not_exist (a INT) USING iceberg").collect()
    assert "olh_spark_reader" in str(e.value)


def test_trino_access_control_for_service_users():
    ro, rw = os.environ["OLH_TRINO_RO_PASSWORD"], os.environ["OLH_TRINO_RW_PASSWORD"]
    assert trino_direct("olh_ro", ro, f"SELECT count(*) FROM {GOLD}")[0][0] > 0
    for user, pw, sql in (
        ("olh_ro", ro, f"CREATE TABLE lakehouse.{NS}.must_not_exist AS SELECT 1 AS a"),
        ("olh_ro", ro, f"SELECT count(*) FROM lakehouse_rw.{NS}.trino_written"),
        ("olh_ro", ro, "SELECT * FROM system.runtime.nodes"),
        ("olh_rw", rw, "SELECT * FROM system.runtime.queries"),
        ("olh_rw", rw, "SET SESSION query_max_memory = '100GB'"),
    ):
        with pytest.raises(trino.exceptions.TrinoQueryError) as e:
            trino_direct(user, pw, sql)
        assert e.value.error_name == "PERMISSION_DENIED", (user, sql, str(e.value))
    with pytest.raises(Exception, match="401"):
        trino_direct("olh_rw", "wrong-password", "SELECT 1")
    hdr = {"X-Trino-User": "olh_rw"}
    # no password over HTTPS, and no unauthenticated access over plain HTTP either
    assert (
        httpx.post(
            f"{TRINO}/v1/statement",
            content="SELECT 1",
            headers=hdr,
            verify=ssl.create_default_context(cafile=trino_cert()),
        ).status_code
        == 401
    )
    assert httpx.post(f"{TRINO_HTTP}/v1/statement", content="SELECT 1", headers=hdr).status_code in (401, 403)


def test_spark_connect_requires_token():
    s = spark_session(None)
    try:
        with pytest.raises(Exception, match="(?i)unauthenticated|authentication"):
            s.sql("SELECT 1").collect()
    finally:
        with contextlib.suppress(Exception):
            s.stop()
    s = spark_session("not-the-token")
    try:
        with pytest.raises(Exception, match="(?i)unauthenticated|invalid authentication"):
            s.sql("SELECT 1").collect()
    finally:
        with contextlib.suppress(Exception):
            s.stop()


@pytest.mark.parametrize(
    ("role", "sql", "status"),
    [
        ("viewer", f"SELECT count(*) FROM {GOLD}", 403),
        ("analyst", f"INSERT INTO lakehouse.{NS}.trino_written VALUES ('XXX', 1, 0.0, DATE '2024-01-01')", 403),
        ("analyst", f"CREATE TABLE lakehouse.{NS}.must_not_exist AS SELECT 1 AS a", 403),
        ("analyst", f"DROP TABLE lakehouse.{NS}.trino_written", 403),
        ("analyst", f"SELECT count(*) FROM lakehouse_rw.{NS}.trino_written", 403),
        ("analyst", "SELECT * FROM system.runtime.nodes", 403),
        ("engineer", "SELECT * FROM system.runtime.queries", 403),
        ("engineer", "SHOW SCHEMAS FROM system", 403),
        ("engineer", "SELECT * FROM TABLE(system.query(query => 'SELECT 1'))", 403),
        ("engineer", "SET SESSION query_max_run_time = '100d'", 403),
        ("engineer", "CALL lakehouse.system.rollback_to_snapshot('gld_markets', 'fct_daily_features', 1)", 403),
        ("engineer", f"CREATE TABLE lakehouse.{NS}.x WITH (location = 's3://lakehouse/elsewhere') AS SELECT 1 a", 403),
        ("engineer", "SELECT 1; SELECT 2", 400),
    ],
)
def test_api_trino_guard(users, role, sql, status):
    r = users[role].post("/sql/execute", json={"sql": sql, "engine": "trino"})
    assert r.status_code == status, (role, sql, r.status_code, r.text)


def test_api_trino_denials_are_audited(users):
    users["analyst"].post("/sql/execute", json={"sql": "SELECT * FROM system.runtime.nodes", "engine": "trino"})
    events = users["admin"].ok("GET", "/audit", params={"limit": 100})
    assert any(
        e["action"] == "sql.execute" and e["outcome"] == "denied" and e["resource"].startswith("[trino] SELECT")
        for e in events
    )


def test_api_trino_cancel(users):
    """A long Trino query is cancelled through the API: the request ends with 408, history says
    cancelled, and Trino reports the query as USER_CANCELED."""
    a = users["analyst"]
    qid = uuid.uuid4().hex
    sql = (
        f"SELECT count(*) FROM {GOLD} x CROSS JOIN {GOLD} y CROSS JOIN {GOLD} z "
        "WHERE x.ret_1d + y.ret_1d + z.ret_1d > 1000"
    )
    out: dict = {}

    def go():
        out["r"] = a.post("/sql/execute", json={"sql": sql, "engine": "trino", "query_id": qid})

    th = threading.Thread(target=go)
    th.start()
    deadline = time.time() + 30
    while time.time() < deadline:
        time.sleep(1)
        if a.ok("POST", f"/sql/{qid}/cancel")["cancelled"]:
            break
    else:
        raise AssertionError("query never became cancellable")
    th.join(60)
    assert out["r"].status_code == 408, out["r"].text
    hist = {h["id"]: h for h in a.ok("GET", "/sql/history", params={"limit": 20})}
    assert hist[qid]["status"] == "cancelled" and hist[qid]["engine"] == "trino"
    r = httpx.get(
        f"{TRINO}/v1/query",
        auth=("olh_ro", os.environ["OLH_TRINO_RO_PASSWORD"]),
        timeout=30,
        verify=ssl.create_default_context(cafile=trino_cert()),
    )
    assert r.status_code == 200, r.text
    mine = [
        q
        for q in r.json()
        if q.get("query", "").startswith("SELECT count(*) FROM lakehouse.gld_markets")
        and "CROSS JOIN" in q.get("query", "")
    ]
    assert mine and all(q["state"] == "FAILED" and q.get("errorCode", {}).get("name") == "USER_CANCELED" for q in mine)


def test_a_distance_is_the_same_on_both_engines(users):
    """``distance_km`` has another name on Trino (ADR-0185)."""
    sql = "SELECT round(distance_km(59.3293, 18.0686, 40.7128, -74.0060)) AS km"
    assert {engine: rows(users["analyst"], sql, engine)[0][0] for engine in ("duckdb", "trino")} == {
        "duckdb": 6320.0,
        "trino": 6320.0,
    }
