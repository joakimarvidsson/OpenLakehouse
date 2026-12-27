"""Agent-drafted SQL models (ADR-0058): engineers get propose_model; drafts are checked like the create route
and only proposed; the user creates the model with their own token."""

from __future__ import annotations

from test_agent import call, env  # noqa: F401 — the agent test fixture


def _seed():
    from openlakehouse.db import Project, SqlModel, session_scope

    with session_scope() as db:
        proj = Project(name="sales", created_by="x")
        db.add(proj)
        db.add(Project(name="empty", created_by="x"))
        db.flush()
        db.add(
            SqlModel(
                project_id=proj.id,
                name="stg_orders",
                namespace="mdl_sales",
                sql="SELECT order_id, customer, amount FROM lakehouse.gld_sales.fct_orders",
                created_by="x",
            )
        )
        db.commit()


GOOD = "SELECT customer, sum(amount) AS revenue FROM {{ ref('stg_orders') }} GROUP BY customer"


def test_only_engineers_get_the_tool(env):  # noqa: F811
    for role, has in (("analyst", False), ("engineer", True)):
        env["local"].script = [{"content": "ok"}]
        env["turn"](role, "Draft a model")
        names = {t["function"]["name"] for t in env["local"].requests[-1]["tools"]}
        assert ("propose_model" in names) is has
    env["local"].script = [
        call("propose_model", {"project": "sales", "name": "x", "sql": "SELECT 1"}),
        {"content": "no"},
    ]
    out = env["turn"]("analyst", "draft a model").json()
    assert out["proposals"] == [] and out["steps"][0]["ok"] is False


def test_drafts_are_checked_and_only_proposed(env):  # noqa: F811
    from openlakehouse.db import SqlModel, session_scope

    _seed()
    bad = [
        ({"project": "nope", "name": "rev", "sql": GOOD}, "unknown project"),
        ({"project": "sales", "name": "Bad-Name", "sql": GOOD}, "model names are"),
        ({"project": "sales", "name": "stg_orders", "sql": GOOD}, "already exists"),
        ({"project": "sales", "name": "rev", "sql": "SELECT * FROM {{ ref('missing') }}"}, "unknown model"),
        ({"project": "sales", "name": "rev", "sql": "DELETE FROM lakehouse.gld_sales.fct_orders"}, "SELECT"),
        ({"project": "sales", "name": "rev", "sql": "SELECT 1; SELECT 2"}, "exactly one SELECT"),
        ({"project": "empty", "name": "rev", "sql": "SELECT * FROM {{ ref('stg_orders') }}"}, "unknown model"),
    ]
    env["local"].script = [call("propose_model", {**a, "description": "d"}, f"c{i}") for i, (a, _) in enumerate(bad)]
    env["local"].script += [
        call(
            "propose_model",
            {
                "project": "sales",
                "name": "customer_revenue",
                "sql": GOOD + ";",
                "description": " Revenue  per customer ",
            },
            "ok",
        ),
        {"content": "I drafted customer_revenue."},
    ]
    out = env["turn"]("engineer", "Draft a model of revenue per customer in sales").json()
    assert [s["ok"] for s in out["steps"]] == [False] * len(bad) + [True]
    texts = [m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"]
    for text, (_, msg) in zip(texts, bad, strict=False):
        assert text.startswith("Error") and msg in text, text
    assert out["proposals"] == [
        {
            "kind": "model",
            "project": "sales",
            "name": "customer_revenue",
            "sql": GOOD,
            "description": "Revenue per customer",
        }
    ]
    with session_scope() as db:  # nothing was created
        assert [m.name for m in db.query(SqlModel)] == ["stg_orders"]
    # The user creates it with the regular route, which accepts exactly what was proposed.
    p = out["proposals"][0]
    r = env["req"]("POST", "/projects/sales/models", "engineer", json={k: p[k] for k in ("name", "sql", "description")})
    assert r.status_code == 201, r.text


EDIT = "SELECT order_id, customer, amount FROM lakehouse.gld_sales.fct_orders WHERE amount > 6"
BASE = "SELECT order_id, customer, amount FROM lakehouse.gld_sales.fct_orders"


def _edit(**kw):
    return call("propose_model_edit", {"project": "sales", "name": "stg_orders", "sql": EDIT, "summary": "s", **kw})


def _proposed(env, **kw):  # noqa: F811
    env["local"].script = [_edit(**kw), {"content": "done"}]
    out = env["turn"]("engineer", "Change stg_orders").json()
    text = next(m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool")
    return out["proposals"], text


def test_edits_are_checked_and_applied_only_by_the_user(env):  # noqa: F811
    _seed()
    created = {"name": "rev", "sql": GOOD, "description": ""}
    assert env["req"]("POST", "/projects/sales/models", "engineer", json=created).status_code == 201
    for kw, msg in (
        ({"project": "nope"}, "unknown project"),
        ({"name": "nope"}, "not found"),
        ({"sql": BASE + " ;"}, "same as the current SQL"),
        ({"sql": "DROP TABLE x"}, "SELECT"),
        ({"sql": "SELECT * FROM {{ ref('rev') }}"}, "cycle"),
    ):
        proposals, text = _proposed(env, **kw)
        assert proposals == [] and text.startswith("Error") and msg in text, text
    (p,), _ = _proposed(env)
    assert p == {
        "kind": "model_edit",
        "project": "sales",
        "name": "stg_orders",
        "sql": EDIT,
        "base_sql": BASE,
        "summary": "s",
        "removed_columns": [],
        "broken_tests": [],
        "used_by": [],
    }
    path = "/projects/sales/models/stg_orders"
    assert env["req"]("GET", path, "engineer").json()["sql"] == BASE  # nothing changed yet
    body = {"sql": p["sql"], "expected_sql": p["base_sql"]}
    assert env["req"]("PUT", path, "analyst", json=body).status_code == 403
    assert env["req"]("PUT", path, "engineer", json=body).json()["sql"] == EDIT
    # Applying it again, or after somebody else's change, is refused instead of overwriting their work.
    r = env["req"]("PUT", path, "engineer", json={**body, "sql": "SELECT 1 AS n"})
    assert r.status_code == 409 and env["req"]("GET", path, "engineer").json()["sql"] == EDIT


def test_an_edit_reports_what_it_breaks_and_long_models_are_not_edited(env, monkeypatch):  # noqa: F811
    from openlakehouse.db import Dashboard, DashboardWidget, Project, SqlModel, session_scope
    from openlakehouse.routers import catalog
    from pyiceberg.exceptions import NoSuchTableError

    class NotBuilt:
        def load_table(self, ident):
            raise NoSuchTableError(ident)

    monkeypatch.setattr(catalog, "principal_catalog", lambda p, env="prod", access=None: NotBuilt())
    _seed()
    with session_scope() as db:
        proj = db.query(Project).filter_by(name="sales").one()
        rows = {"rev": GOOD, "ids": "SELECT order_id FROM {{ ref('stg_orders') }}"}
        for name, sql in rows.items():
            db.add(SqlModel(project_id=proj.id, name=name, namespace="mdl_sales", sql=sql, created_by="x"))
        d = Dashboard(name="Board", created_by="x")
        d.widgets = [DashboardWidget(title="All", sql="SELECT * FROM lakehouse.mdl_sales.stg_orders")]
        db.add(d)
        db.commit()
    tests = [{"type": "not_null", "column": "customer"}, {"type": "min_rows", "min_rows": 1}]
    path = "/projects/sales/models/stg_orders"
    assert env["req"]("PUT", path, "engineer", json={"tests": tests}).status_code == 200
    (p,), _ = _proposed(env, sql="SELECT order_id, amount FROM lakehouse.gld_sales.fct_orders")
    assert p["removed_columns"] == ["customer"] and [t["type"] for t in p["broken_tests"]] == ["not_null"]
    # "ids" does not use the column; "All" selects every column, so it may be affected
    assert [(u["name"], u["columns"]) for u in p["used_by"]] == [("rev", ["customer"]), ("Board", None)]
    with session_scope() as db:
        m = db.query(SqlModel).filter_by(name="stg_orders").one()
        m.materialization, m.unique_key = "incremental", ["customer"]
        db.commit()
    proposals, text = _proposed(env, sql="SELECT order_id, amount FROM lakehouse.gld_sales.fct_orders")
    assert proposals == [] and "unique key" in text
    with session_scope() as db:
        db.query(SqlModel).filter_by(name="stg_orders").one().sql = BASE + " -- " + "x" * 4000
        db.commit()
    proposals, text = _proposed(env)
    assert proposals == [] and "too long" in text


def test_only_engineers_get_the_edit_tool(env):  # noqa: F811
    env["local"].script = [_edit(), {"content": "no"}]
    out = env["turn"]("analyst", "Change stg_orders").json()
    names = {t["function"]["name"] for t in env["local"].requests[0]["tools"]}
    assert "propose_model_edit" not in names and out["proposals"] == [] and out["steps"][0]["ok"] is False


def test_the_engine_plans_a_drafted_model(env, monkeypatch):  # noqa: F811
    """ADR-0073: a wrong column goes back to the model, unless a referenced model has no up-to-date table yet."""
    from openlakehouse.lakehouse.query import SqlRejected
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.routers import mcp

    real, seen, built = mcp.query_service(), [], []

    class Engine:
        def execute(self, sql, *a, **kw):
            seen.append(sql)
            if "amuont" in sql:
                raise SqlRejected('Binder Error: Referenced column "amuont" not found in FROM clause!')
            return real.execute(sql, *a, **kw)

    def describe(ns, table, p, *a):
        if not built:
            raise mcp.HTTPException(404, "Table not found")
        fields = [{"id": i, "name": n, "type": "string", "required": False, "doc": None} for i, n in enumerate(built)]
        return {"namespace": ns, "name": table, "schema": fields, "properties": {}}

    monkeypatch.setattr(mcp, "query_service", lambda: Engine())
    monkeypatch.setattr(catalog_routes, "get_table", describe)
    _seed()
    proposals, text = _proposed(env, sql=EDIT.replace("amount >", "amuont >"))
    assert proposals == [] and "amuont" in text
    assert _proposed(env)[0] and seen[-1] == f"EXPLAIN {EDIT}"

    def draft(sql):
        env["local"].script = [
            call("propose_model", {"project": "sales", "name": "rev", "sql": sql, "description": "d"}),
            {"content": "done"},
        ]
        return env["turn"]("engineer", "Draft a model").json()["proposals"]

    bad = GOOD.replace("sum(amount)", "sum(amuont)")
    n = len(seen)
    assert draft(bad)  # stg_orders is not built: nothing to plan against
    built[:] = ["order_id", "customer"]  # built before amount was added
    assert draft(bad) and len(seen) == n
    built.append("amount")
    assert draft(bad) == [] and "FROM lakehouse.mdl_sales.stg_orders" in seen[-1]
    assert draft(GOOD)
