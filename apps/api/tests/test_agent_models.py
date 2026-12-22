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
        env["turn"](role, "hi")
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
