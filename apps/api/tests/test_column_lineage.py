"""Where a column comes from and what it goes into (ADR-0095), read from the stored SQL of the models."""

from __future__ import annotations

import pytest
from test_actions import env, tool  # noqa: F401 - the catalog fixture

T = "gld_markets.daily_close"
L = f"lakehouse.{T}"
B = "lakehouse.gld_x.b"
SCHEMAS = ((T, (("symbol", "string"), ("close_usd", "double"))), ("gld_x.b", (("symbol", "string"), ("x", "int"))))


@pytest.mark.parametrize(
    ("sql", "column", "sources"),
    [
        (f"SELECT close_usd * 2 AS p FROM {L}", "p", {(T, "close_usd")}),
        (f"SELECT * FROM {L}", "close_usd", {(T, "close_usd")}),
        (f"WITH c AS (SELECT symbol AS s, close_usd FROM {L}) SELECT s FROM c GROUP BY s", "s", {(T, "symbol")}),
        (f"SELECT x + close_usd AS y FROM {L} JOIN {B} USING (symbol)", "y", {(T, "close_usd"), ("gld_x.b", "x")}),
        (f"SELECT avg(close_usd) OVER (PARTITION BY symbol) AS a FROM {L}", "a", {(T, "close_usd"), (T, "symbol")}),
        (f"SELECT symbol AS k FROM {L} UNION ALL SELECT x FROM {B}", "k", {(T, "symbol"), ("gld_x.b", "x")}),
        (f"SELECT symbol FROM {L} WHERE close_usd > 1", "symbol", {(T, "symbol")}),  # a filter is not a value
        (f"SELECT count(*) AS n, 1 AS one FROM {L}", "one", set()),
    ],
)
def test_what_a_column_is_computed_from(sql, column, sources):
    from openlakehouse.column_lineage import trace

    assert set(trace(sql, SCHEMAS)[column][1]) == sources


def test_sql_that_cannot_be_read_gives_nothing():
    from openlakehouse.column_lineage import trace

    assert trace("SELECT ((( FROM", ()) is None


@pytest.fixture
def models(env):  # noqa: F811
    from openlakehouse.db import LineageEdge, Project, SqlModel, session_scope

    with session_scope() as db:
        proj = Project(name="markets", created_by="ana")
        db.add(proj)
        db.flush()
        for name, sql in (
            ("prices", f"SELECT symbol, close_usd * 0.9 AS eur FROM {L}"),
            ("best", "SELECT max(eur) AS top_eur FROM {{ ref('prices') }}"),
            ("names", "SELECT DISTINCT symbol FROM {{ ref('prices') }}"),
            ("loop_a", "SELECT v FROM {{ ref('loop_b') }}"),
            ("loop_b", "SELECT v FROM {{ ref('loop_a') }}"),
        ):
            db.add(SqlModel(project_id=proj.id, name=name, namespace="mdl_markets", sql=sql, created_by="ana"))
        db.add(LineageEdge(source="slv_m.raw", target=T, pipeline="loader", step="s", run_id="r"))
        db.commit()

    def get(table, column, user="vic"):
        ns, name = table.split(".")
        return env["client"].get(
            f"/api/catalog/tables/{ns}/{name}/column-lineage",
            params={"column": column},
            headers={"Authorization": f"Bearer {env['sessions'][user]}"},
        )

    return get


def _steps(edges):
    return [(e["from_table"], e["from_column"], e["to_table"], e["to_column"]) for e in edges]


def test_through_several_models_in_both_directions(models):
    down = models(T, "CLOSE_USD").json()
    assert _steps(down["downstream"]) == [
        (T, "close_usd", "mdl_markets.prices", "eur"),
        ("mdl_markets.prices", "eur", "mdl_markets.best", "top_eur"),
    ]
    assert down["downstream"][0]["model"] == "prices" and "0.9" in down["downstream"][0]["expression"]
    # Tables that are not built yet have lineage too. Before the first model comes the pipeline, without columns.
    up = models("mdl_markets.best", "top_eur").json()
    assert _steps(up["upstream"]) == [
        ("mdl_markets.prices", "eur", "mdl_markets.best", "top_eur"),
        (T, "close_usd", "mdl_markets.prices", "eur"),
        ("slv_m.raw", None, T, "close_usd"),
    ]
    assert up["upstream"][-1]["pipeline"] == "loader" and up["unread_models"] == []


def test_a_circle_ends(models):
    out = models("mdl_markets.loop_a", "v").json()
    assert len(out["upstream"]) == 2 and len(out["downstream"]) == 2


def test_unknown_names(models):
    assert models(T, "nope").status_code == 404
    assert models("gld_markets.nope", "x").status_code == 404


def test_connected_apps_can_ask(env, models):  # noqa: F811
    r = tool(
        env, env["sessions"]["vic"], "column_lineage", namespace="gld_markets", table="daily_close", column="symbol"
    )
    tos = [e["to_table"] for e in r["result"]["structuredContent"]["downstream"]]
    assert tos == ["mdl_markets.prices", "mdl_markets.names"]
