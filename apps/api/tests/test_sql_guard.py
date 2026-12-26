import duckdb
import pytest
from openlakehouse.lakehouse.query import QueryService, SqlRejected, _jsonable, check_allowed, connect


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select * from lakehouse.gld_markets.fct_daily_features limit 5",
        "WITH a AS (SELECT 1) SELECT * FROM a",
        "EXPLAIN SELECT 1",
    ],
)
def test_reads_allowed_for_readers(sql):
    assert check_allowed(sql, "read") in ("select", "explain")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO lakehouse.brz_x.t VALUES (1)",
        "DELETE FROM lakehouse.slv_x.t WHERE id = 1",
        "UPDATE lakehouse.slv_x.t SET a = 1",
        "CREATE TABLE lakehouse.sbx_x.t (a INT)",
        "DROP TABLE lakehouse.sbx_x.t",
    ],
)
def test_writes_rejected_for_readers(sql):
    with pytest.raises(SqlRejected, match="engineer"):
        check_allowed(sql, "read")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO lakehouse.brz_x.t VALUES (1)",
        "  -- comment\nDELETE FROM lakehouse.slv_x.t WHERE id = 1",
        "create table if not exists lakehouse.sbx_x.t (a int)",
    ],
)
def test_lakehouse_writes_allowed_for_writers(sql):
    check_allowed(sql, "write")


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE local_t (a INT)",  # shared in-memory DB: refused
        "CREATE SECRET s (TYPE s3, KEY_ID 'a')",
        "CREATE MACRO m(a) AS a",
        "INSERT INTO local_t VALUES (1)",
    ],
)
def test_non_lakehouse_writes_rejected_for_writers(sql):
    with pytest.raises(SqlRejected):
        check_allowed(sql, "write")


@pytest.mark.parametrize(
    "sql",
    [
        "ATTACH 'x.db' AS x",
        "DETACH lakehouse",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET threads = 1",
        "COPY (SELECT 1) TO '/tmp/x.csv'",
        "EXPORT DATABASE '/tmp/x'",
        "CALL duckdb_settings()",
    ],
)
@pytest.mark.parametrize("access", ["read", "write"])
def test_engine_state_statements_always_rejected(sql, access):
    with pytest.raises(SqlRejected):
        check_allowed(sql, access)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM register_external_resource('t', 'n', MAP {'a': 'b'})",
        "SELECT * FROM \"Destroy_External_Resource\" ('glob', 'x')",
        "SELECT * FROM enable_logging('HTTP')",
        "WITH a AS (SELECT * FROM truncate_duckdb_logs()) SELECT 1",
    ],
)
def test_functions_that_change_the_engine_are_rejected(sql):
    for access in ("read", "write"):
        with pytest.raises(SqlRejected, match="is not permitted"):
            check_allowed(sql, access)


def test_sql_means_what_it_did_before_duckdb_2():
    sql = "SELECT 1 // 0, 5 % 0, list_transform([1], x -> x + 1), 'abc' ~ 'b', 'abc' ~ 'a.c'"
    assert connect().execute(sql).fetchone() == (None, None, [2], False, True)


def test_multiple_statements_rejected():
    with pytest.raises(SqlRejected, match="one statement"):
        check_allowed("SELECT 1; SELECT 2", "read")


def test_parse_errors_rejected():
    with pytest.raises(SqlRejected, match="parse"):
        check_allowed("SELEC 1 FROM", "read")


def test_jsonable_handles_engine_types():
    import datetime as dt
    import decimal

    assert _jsonable(decimal.Decimal("1.5")) == 1.5
    assert _jsonable(dt.date(2024, 1, 2)) == "2024-01-02"
    assert _jsonable(float("nan")) == "nan"
    assert _jsonable(b"\x00") == "AA=="


# ---- CREATE TABLE ... AS (runs in two steps, because DuckDB's own needs local files) ------------------------------


def test_only_the_plain_form_is_split():
    from openlakehouse.lakehouse.query import create_as

    c = create_as(
        '-- note\ncreate table if not exists lakehouse.sbx_x."My t" as\nWITH a AS (SELECT 1 AS n) SELECT * FROM a;'
    )
    assert c is not None and c.if_not_exists and c.table == 'lakehouse.sbx_x."My t"'
    assert c.query == "WITH a AS (SELECT 1 AS n) SELECT * FROM a"
    for sql in (
        "CREATE TABLE lakehouse.sbx_x.t (a INT)",
        "CREATE OR REPLACE TABLE lakehouse.sbx_x.t AS SELECT 1",
        "CREATE TABLE lakehouse.sbx_x.t AS SELECT 1 WITH NO DATA",
        "CREATE TABLE other.sbx_x.t AS SELECT 1",
        "INSERT INTO lakehouse.sbx_x.t SELECT 1",
    ):
        assert create_as(sql) is None, sql


@pytest.fixture
def service(monkeypatch):
    con = duckdb.connect(":memory:")
    con.execute("ATTACH ':memory:' AS lakehouse")
    con.execute("CREATE SCHEMA lakehouse.sbx_x")

    class Engine:
        def cursor(self):
            return con.cursor()

    svc = QueryService()
    monkeypatch.setattr(svc, "_engine", lambda access, environment="prod": Engine())
    yield svc, con
    con.close()


def test_create_table_as_stores_the_rows_in_types_iceberg_has(service):
    svc, con = service
    q = """SELECT sum(i) AS total, i % 2 AS odd, 'x' AS "odd ""name\""", NULL AS nothing, 1::UTINYINT AS tiny,
           'a'::ENUM ('a', 'b') AS e FROM range(4) t(i) GROUP BY ALL ORDER BY odd -- the end"""
    res = svc.execute(f"CREATE TABLE lakehouse.sbx_x.t AS {q}", "write", 10)
    assert (res.statement_type, res.rows) == ("create", [[2]])
    types = {r[0]: r[1] for r in con.execute("DESCRIBE lakehouse.sbx_x.t").fetchall()}
    assert types == {
        "total": "DECIMAL(38,0)",
        "odd": "BIGINT",
        'odd "name"': "VARCHAR",
        "nothing": "INTEGER",
        "tiny": "INTEGER",
        "e": "VARCHAR",
    }
    assert con.execute("SELECT total, odd FROM lakehouse.sbx_x.t ORDER BY 2").fetchall() == [(2, 0), (4, 1)]

    with pytest.raises(duckdb.CatalogException, match="already exists"):
        svc.execute("CREATE TABLE lakehouse.sbx_x.t AS SELECT 1 AS n", "write", 10)
    assert svc.execute("CREATE TABLE IF NOT EXISTS lakehouse.sbx_x.t AS SELECT 1 AS n", "write", 10).rows == [[0]]
    assert con.execute("SELECT count(*) FROM lakehouse.sbx_x.t").fetchone() == (2,)


def test_a_failed_create_table_as_leaves_no_table(service):
    svc, con = service
    with pytest.raises(duckdb.Error):
        svc.execute("CREATE TABLE lakehouse.sbx_x.bad AS SELECT error('stop') AS n", "write", 10)
    assert con.execute("SELECT count(*) FROM information_schema.tables").fetchone() == (0,)
    with pytest.raises(SqlRejected):
        svc.execute("CREATE TABLE lakehouse.sbx_x.t AS SELECT 1 AS n", "read", 10)
