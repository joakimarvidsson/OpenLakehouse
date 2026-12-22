"""What uses a table or column (ADR-0068): read from stored SQL, as the caller, erring on reporting too much."""

from __future__ import annotations

import pytest
from test_actions import auth, env, tool  # noqa: F401 — the catalog fixture

T = "gld_markets.daily_close"
COLS = ["symbol", "close_usd", "day", "info"]
L = f"lakehouse.{T}"


@pytest.mark.parametrize(
    ("sql", "used"),
    [
        (f"SELECT symbol FROM {L}", ["symbol"]),
        (f"SELECT SYMBOL FROM {T.upper()} WHERE day > $d", ["symbol", "day"]),
        (f"SELECT count(*) FROM {L}", []),
        (f"SELECT d.symbol, o.close_usd FROM {L} d JOIN lakehouse.gld_x.other o ON o.k = d.day", ["symbol", "day"]),
        (f"SELECT o.k FROM {L} JOIN lakehouse.gld_x.other o USING (symbol)", ["symbol"]),
        (f"SELECT o.k FROM {L} d NATURAL JOIN lakehouse.gld_x.other o", None),
        (f"SELECT * FROM {L}", None),
        (f"SELECT d.* FROM {L} d JOIN lakehouse.gld_x.other o ON true", None),
        (f"SELECT o.* FROM {L} d JOIN lakehouse.gld_x.other o ON o.k = d.symbol", ["symbol"]),
        (f"SELECT max(COLUMNS(*)) FROM {L}", None),
        (f"SELECT d FROM {L} d", None),
        (f"SELECT info.source FROM {L}", ["info"]),
        (f"WITH c AS (SELECT symbol, close_usd AS p FROM {L}) SELECT p FROM c", ["symbol", "close_usd"]),
        (f"SELECT k FROM lakehouse.gld_x.other o WHERE EXISTS (SELECT 1 FROM {L} d WHERE d.day = o.k)", ["day"]),
        (f"SELECT symbol FROM {L} d WHERE (SELECT max(k) FROM gld_x.other o WHERE o.k = d.day) > 1", ["symbol", "day"]),
        (f"SELECT symbol FROM {L} UNION ALL SELECT day FROM {L}", ["symbol", "day"]),
        (f"SELECT symbol FROM {L} ORDER BY close_usd", ["symbol", "close_usd"]),
        (f"PIVOT {L} ON symbol USING sum(close_usd)", None),
        (f"SELECT ((( FROM {L}", None),  # it does not parse, but it names the table
    ],
)
def test_columns_a_query_takes_from_a_table(sql, used):
    from openlakehouse.usage import columns_used

    assert columns_used(sql, T, COLS) == (True, used)


@pytest.mark.parametrize(
    "sql",
    ["SELECT symbol FROM lakehouse.gld_markets.other", f"SELECT '{T}' AS name", f"SELECT 1 FROM memory.{T}", "((("],
)
def test_queries_that_do_not_read_the_table(sql):
    from openlakehouse.usage import columns_used

    assert columns_used(sql, T, COLS)[0] is False


@pytest.fixture
def uses(env):  # noqa: F811
    from openlakehouse.db import Dashboard, DashboardWidget, LineageEdge, Project, SavedQuery, SqlModel, session_scope

    with session_scope() as db:
        proj = Project(name="markets", created_by="ana")
        db.add(proj)
        db.flush()
        for name, sql in (
            ("prices", f"SELECT symbol, close_usd FROM {L}"),
            ("top", "SELECT symbol FROM {{ ref('prices') }}"),
            ("all_rows", f"SELECT * FROM {L}"),
        ):
            db.add(SqlModel(project_id=proj.id, name=name, namespace="mdl_markets", sql=sql, created_by="ana"))
        q = SavedQuery(name="Closes", sql=f"SELECT close_usd FROM {L}", created_by="ana")
        db.add(q)
        db.flush()
        d = Dashboard(name="Board", created_by="ana")
        d.widgets = [
            DashboardWidget(title="Symbols", sql=f"SELECT count(DISTINCT symbol) AS n FROM {L}"),
            DashboardWidget(title="Closes", saved_query_id=q.id),
            DashboardWidget(title="Other", sql="SELECT 1 AS n"),
        ]
        db.add(d)
        for source, target, pipeline in (
            (T, "gld_markets.features", "features"),
            (T, "gld_markets.features", "features"),  # a second run is the same use
            (T, "mdl_markets.prices", "sql_models"),
            (T, "dev:" + T, "catalog.promote"),
            ("slv_markets.prices", T, "daily_prices"),
        ):
            db.add(LineageEdge(source=source, target=target, pipeline=pipeline, step="s", run_id="r"))
        db.commit()
    return env


def _get(env, user="ana", table="daily_close", **params):  # noqa: F811
    url = f"/api/catalog/tables/gld_markets/{table}/usage"
    return env["client"].get(url, params=params, headers=auth(env, user))


def _names(body):
    return [(u["kind"], u.get("widget") or u["name"], u["columns"]) for u in body["used_by"]]


def test_models_dashboards_queries_and_pipelines_are_listed(uses):
    body = _get(uses).json()
    assert body["exists"] is True and _names(body) == [
        ("model", "all_rows", None),
        ("model", "prices", ["symbol", "close_usd"]),
        ("dashboard", "Symbols", ["symbol"]),
        ("dashboard", "Closes", ["close_usd"]),
        ("saved_query", "Closes", ["close_usd"]),
        ("pipeline", "features", None),
    ]
    assert body["used_by"][1]["table"] == "mdl_markets.prices"  # so its own uses can be looked up next
    by_column = _get(uses, column="SYMBOL").json()
    assert [n for _, n, _ in _names(by_column)] == ["all_rows", "prices", "Symbols", "features"]
    assert _get(uses, column="nope").status_code == 404


def test_viewers_do_not_see_saved_queries_and_signing_in_is_required(uses):
    assert "saved_query" not in {u["kind"] for u in _get(uses, "vic").json()["used_by"]}
    assert uses["client"].get("/api/catalog/tables/gld_markets/daily_close/usage").status_code == 401


def test_a_table_that_is_not_built_can_have_uses(uses):
    url = "/api/catalog/tables/mdl_markets/prices/usage"
    body = uses["client"].get(url, headers=auth(uses, "ana")).json()
    assert body["exists"] is False and _names(body) == [("model", "top", ["symbol"])]


def test_the_mcp_tool_answers_as_the_caller(uses):
    args = {"namespace": "gld_markets", "table": "daily_close", "column": "close_usd"}
    r = tool(uses, uses["sessions"]["vic"], "table_usage", **args)["result"]
    names = [u.get("widget") or u["name"] for u in r["structuredContent"]["used_by"]]
    assert names == ["all_rows", "prices", "Closes", "features"]
