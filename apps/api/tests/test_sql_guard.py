import pytest
from openlakehouse.lakehouse.query import SqlRejected, _jsonable, check_allowed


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
