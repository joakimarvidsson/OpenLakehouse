"""Sums over a table whose rows a join repeats (ADR-0231)."""

from __future__ import annotations

import duckdb
import pytest
from openlakehouse import repeats

DEATHS, COUNTIES, STATES = "lakehouse.roads.by_year", "lakehouse.places.counties", "lakehouse.places.states"


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS lakehouse")
    con.execute("CREATE SCHEMA lakehouse.roads")
    con.execute("CREATE SCHEMA lakehouse.places")
    # Deaths on roads of two states, and three of their counties.
    con.execute(
        f"CREATE TABLE {DEATHS} AS FROM (VALUES ('TX', 2023, 4291), ('TX', 2024, 4160), ('DE', 2024, 124)) t(state, year, deaths)"  # noqa: E501
    )  # noqa: E501
    con.execute(
        f"CREATE TABLE {COUNTIES} AS FROM (VALUES ('48001', 'TX', 58064), ('48003', 'TX', 18334), ('10001', 'DE', 189789)) t(county, state, population)"  # noqa: E501
    )  # noqa: E501
    con.execute(f"CREATE TABLE {STATES} AS FROM (VALUES ('TX', 'Texas'), ('DE', 'Delaware')) t(state, name)")
    return con


def _found(con, sql: str) -> str:
    def describe(ns, table):
        return [{"name": r[0]} for r in con.execute(f"DESCRIBE lakehouse.{ns}.{table}").fetchall()]

    con.execute(sql).fetchall()  # each query here is one that runs
    return repeats.multiplied(sql, describe, lambda q: con.execute(q).fetchall())


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT s.name, sum(d.deaths) FROM {DEATHS} d JOIN {COUNTIES} c ON d.state = c.state JOIN {STATES} s ON s.state = d.state GROUP BY 1",  # noqa: E501
        f"SELECT state, sum(deaths) FROM {DEATHS} JOIN {COUNTIES} USING (state) GROUP BY ALL",
        f"SELECT d.state, 100000 * sum(d.deaths) / sum(c.population) FROM {DEATHS} d, {COUNTIES} c WHERE d.state = c.state GROUP BY d.state",  # noqa: E501
        f"WITH x AS (SELECT sum(d.deaths) AS n FROM {DEATHS} d LEFT JOIN {COUNTIES} c ON c.state = d.state) SELECT n FROM x",  # noqa: E501
        f"SELECT sum(d.deaths) FROM {DEATHS} d CROSS JOIN {STATES} s",
    ],
)
def test_a_sum_over_repeated_rows_is_found(con, sql):
    assert "again and again" in _found(con, sql)


def test_the_note_names_the_table_and_a_way_out(con):
    sql = f"SELECT d.state, sum(d.deaths) FROM {DEATHS} d JOIN {COUNTIES} c ON d.state = c.state GROUP BY 1"
    note = _found(con, sql)
    assert note.startswith(f"{COUNTIES} has up to 2 rows for one state.") and f"Leave {COUNTIES} out" in note
    said = dict(con.execute(sql).fetchall())["TX"]
    assert said == 2 * (4291 + 4160)  # what the note is about


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT s.name, sum(d.deaths) FROM {DEATHS} d JOIN {STATES} s USING (state) GROUP BY 1",
        f"SELECT sum(c.population) FROM {COUNTIES} c JOIN {STATES} s ON s.state = c.state",
        # One year is one row for each state.
        f"SELECT sum(c.population) FROM {COUNTIES} c JOIN {DEATHS} d ON d.state = c.state AND d.year = 2024",
        f"SELECT d.year, sum(c.population) FROM {COUNTIES} c JOIN {DEATHS} d ON d.state = c.state GROUP BY 1",
        # Each county gets the figure of its state.
        f"SELECT c.county AS place, sum(d.deaths) FROM {DEATHS} d JOIN {COUNTIES} c ON d.state = c.state GROUP BY place",  # noqa: E501
        # Both sides of the ratio are repeated alike, and price times amount needs both tables.
        f"SELECT d.state, sum(d.deaths) / sum(d.year) FROM {DEATHS} d JOIN {COUNTIES} c USING (state) GROUP BY 1",
        f"SELECT sum(d.deaths * c.population) FROM {DEATHS} d JOIN {COUNTIES} c USING (state)",
        f"SELECT sum(DISTINCT d.deaths) FROM {DEATHS} d JOIN {COUNTIES} c USING (state)",
        # Added up before the join.
        f"WITH d AS (SELECT state, sum(deaths) AS n FROM {DEATHS} GROUP BY 1), c AS (SELECT state, sum(population) AS p FROM {COUNTIES} GROUP BY 1) SELECT state, n / p FROM d JOIN c USING (state)",  # noqa: E501
        f"SELECT sum(deaths) FROM {DEATHS} SEMI JOIN {COUNTIES} USING (state)",
        f"SELECT sum(deaths) FROM {DEATHS}",
    ],
)
def test_right_sums_are_left_alone(con, sql):
    assert _found(con, sql) == ""


def test_no_sql_is_left_alone(con):
    assert repeats.multiplied("SELECT FROM WHERE", lambda *_: [], lambda _: []) == ""


def test_every_assistant_gets_the_note(con, control_db, monkeypatch):
    """The tables are asked as the user, by MCP and so by the agent and all connected apps."""
    from types import SimpleNamespace

    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    p, asked = Principal(id="u", username="u", role="analyst"), []

    def execute(sql, access, limit, *_, principal=None):
        asked.append((access, principal))
        return SimpleNamespace(rows=con.execute(sql).fetchall())

    monkeypatch.setattr(mcp, "reader", lambda p: p)
    monkeypatch.setattr(mcp, "query_service", lambda: SimpleNamespace(execute=execute))
    monkeypatch.setattr(
        mcp.catalog_routes,
        "column_names",
        lambda p, env, t: [r[0] for r in con.execute(f"DESCRIBE lakehouse.{t}").fetchall()],
    )
    sql = f"SELECT d.state, sum(d.deaths) FROM {DEATHS} d JOIN {COUNTIES} c ON d.state = c.state WHERE d.year = 2024 GROUP BY 1"  # noqa: E501
    assert "again and again" in mcp.join_note(p, sql) and asked == [("read", p)]
