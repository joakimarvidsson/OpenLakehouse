"""Trino statement guard (ADR-0018): mirrors the DuckDB rules, plus catalog routing for writers."""

import pytest
from openlakehouse.lakehouse.query import SqlRejected
from openlakehouse.lakehouse.trino_engine import check_trino

GOLD = "lakehouse.gld_markets.fct_daily_features"


@pytest.mark.parametrize(
    ("sql", "stype"),
    [
        ("SELECT 1", "select"),
        (f"select symbol, count(*) from {GOLD} group by 1", "select"),
        ("WITH a AS (SELECT 1 AS x) SELECT * FROM a", "select"),
        (f"SELECT count(*) FROM {GOLD} FOR VERSION AS OF 123456789", "select"),
        ('SELECT * FROM lakehouse.gld_markets."fct_daily_features$snapshots"', "select"),
        (f"DESCRIBE {GOLD}", "describe"),
        ("SHOW TABLES FROM lakehouse.gld_markets", "show"),
        ("SHOW SCHEMAS FROM lakehouse", "show"),
        (f"EXPLAIN SELECT * FROM {GOLD}", "explain"),
        ("-- comment\nSELECT 1;", "select"),
        ("SELECT * FROM gld_markets.fct_daily_features", "select"),  # session catalog
    ],
)
def test_reads_allowed_for_readers(sql, stype):
    got, routed = check_trino(sql, "read")
    assert got == stype
    assert "lakehouse_rw" not in routed


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO lakehouse.brz_x.t VALUES (1)",
        "CREATE TABLE lakehouse.sbx_x.t AS SELECT 1 AS a",
        "DELETE FROM lakehouse.slv_x.t WHERE id = 1",
        "UPDATE lakehouse.slv_x.t SET a = 1",
        "MERGE INTO lakehouse.a.b t USING lakehouse.a.c s ON t.id = s.id WHEN MATCHED THEN UPDATE SET v = s.v",
        "DROP TABLE lakehouse.sbx_x.t",
        "ALTER TABLE lakehouse.sbx_x.t ADD COLUMN c INTEGER",
        "CREATE SCHEMA lakehouse.sbx_new",
        "EXPLAIN ANALYZE INSERT INTO lakehouse.brz_x.t VALUES (1)",
    ],
)
def test_writes_rejected_for_readers(sql):
    with pytest.raises(SqlRejected, match="engineer"):
        check_trino(sql, "read")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM lakehouse_rw.gld_markets.fct_daily_features",
        'SELECT * FROM "lakehouse_rw".gld_markets.fct_daily_features',
        "SHOW SCHEMAS FROM lakehouse_rw",
    ],
)
def test_writer_catalog_requires_engineer(sql):
    with pytest.raises(SqlRejected, match="engineer"):
        check_trino(sql, "read")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM system.runtime.nodes",
        'SELECT * FROM "system".runtime.queries',
        "SELECT * FROM system.metadata.catalogs",
        "SHOW SCHEMAS FROM system",
        "SHOW TABLES FROM system.runtime",
        'SELECT * FROM jmx.current."java.lang:type=runtime"',
        "SELECT * FROM tpch.tiny.nation",
        "SELECT * FROM memory.default.t",
        "SELECT * FROM TABLE(system.query(query => 'select 1'))",
        "SELECT system.builtin.abs(-1)",
        f"SELECT * FROM {GOLD} t JOIN system.runtime.nodes n ON true",
    ],
)
@pytest.mark.parametrize("access", ["read", "write"])
def test_other_catalogs_and_table_functions_rejected(sql, access):
    with pytest.raises(SqlRejected, match="not permitted"):
        check_trino(sql, access)


@pytest.mark.parametrize(
    "sql",
    [
        "SET SESSION query_max_run_time = '1000d'",
        "SET SESSION lakehouse.vended_credentials = false",
        "RESET SESSION query_max_run_time",
        "SET ROLE ALL",
        "USE lakehouse.gld_markets",
        "START TRANSACTION",
        "COMMIT",
        "CALL lakehouse.system.rollback_to_snapshot('gld_markets', 'fct_daily_features', 1)",
        "ALTER TABLE lakehouse.a.b EXECUTE expire_snapshots(retention_threshold => '0s')",
        "GRANT SELECT ON lakehouse.a.b TO USER x",
        "PREPARE p FROM SELECT 1",
        "EXECUTE p",
        "DEALLOCATE PREPARE p",
        "CREATE VIEW lakehouse.sbx_x.v AS SELECT 1 AS a",
        "CREATE FUNCTION f() RETURNS int RETURN 1",
        "SHOW SESSION",
    ],
)
@pytest.mark.parametrize("access", ["read", "write"])
def test_engine_state_statements_rejected(sql, access):
    with pytest.raises(SqlRejected, match="not permitted"):
        check_trino(sql, access)


def test_one_statement_at_a_time():
    with pytest.raises(SqlRejected, match="one statement"):
        check_trino("SELECT 1; SELECT 2", "read")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO brz_x.t VALUES (1)",
        "CREATE TABLE t AS SELECT 1 AS a",
        "DROP SCHEMA sbx_x",
    ],
)
def test_writes_must_name_the_lakehouse_catalog(sql):
    with pytest.raises(SqlRejected, match="must target"):
        check_trino(sql, "write")


def test_custom_table_location_rejected():
    with pytest.raises(SqlRejected, match="location"):
        check_trino("CREATE TABLE lakehouse.sbx_x.t WITH (location = 's3://lakehouse/x') AS SELECT 1 AS a", "write")


@pytest.mark.parametrize(
    ("sql", "stype", "routed"),
    [
        (
            "CREATE TABLE lakehouse.brz_engines.t WITH (format_version = 2) AS SELECT 1 AS a",
            "create",
            "CREATE TABLE lakehouse_rw.brz_engines.t WITH (format_version = 2) AS SELECT 1 AS a",
        ),
        (
            "INSERT INTO lakehouse.brz_x.t SELECT * FROM \"lakehouse\".brz_x.s WHERE note = 'lakehouse.x'",
            "insert",
            "INSERT INTO lakehouse_rw.brz_x.t SELECT * FROM \"lakehouse_rw\".brz_x.s WHERE note = 'lakehouse.x'",
        ),
        (
            "INSERT INTO lakehouse_rw.brz_x.t VALUES (1)",
            "insert",
            "INSERT INTO lakehouse_rw.brz_x.t VALUES (1)",
        ),
        ("CREATE SCHEMA IF NOT EXISTS lakehouse.brz_x", "create", "CREATE SCHEMA IF NOT EXISTS lakehouse_rw.brz_x"),
        ("DROP TABLE IF EXISTS lakehouse.brz_x.t", "drop", "DROP TABLE IF EXISTS lakehouse_rw.brz_x.t"),
        (f"SELECT count(*) FROM {GOLD}", "select", "SELECT count(*) FROM lakehouse_rw.gld_markets.fct_daily_features"),
    ],
)
def test_writers_are_routed_to_the_writer_catalog(sql, stype, routed):
    assert check_trino(sql, "write") == (stype, routed)
