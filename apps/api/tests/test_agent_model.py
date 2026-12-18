"""Workspace agent against a real model (ADR-0045). Runs only when OLH_ASSISTANT_TEST_URL is set, as for
``test_assistant_model.py``. The catalog tools are stubbed and run_sql runs on a small DuckDB table, so the model has
to find the table with the tools, write the query and answer from its result.
"""

from __future__ import annotations

import os

import duckdb
import pytest
from openlakehouse import agent
from openlakehouse.routers import mcp
from openlakehouse.security import Principal

URL = os.environ.get("OLH_ASSISTANT_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set OLH_ASSISTANT_TEST_URL to run against a real model")


@pytest.fixture
def lake(monkeypatch, control_db):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_URL", URL)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", os.environ.get("OLH_ASSISTANT_TEST_MODEL", "bonsai-2:9b"))
    monkeypatch.setenv("OLH_ASSISTANT_TIMEOUT_S", "1200")
    get_settings.cache_clear()
    con = duckdb.connect()
    con.execute(
        "CREATE SCHEMA s; CREATE TABLE s.o AS SELECT * FROM (VALUES (1, 'ann', 10.0), (2, 'bob', 5.5), (3, 'ann', 4.5))"
        " t(order_id, customer, amount)"
    )

    def sql(p, a):
        r = con.execute(a["sql"].replace("lakehouse.gld_sales.fct_orders", "s.o"))
        return {"columns": [d[0] for d in r.description], "rows": r.fetchall()}

    fakes = {
        "list_namespaces": lambda p, a: {"namespaces": [{"name": "gld_sales", "layer": "gold"}]},
        "list_tables": lambda p, a: {"tables": [{"name": "fct_orders"}] if a["namespace"] == "gld_sales" else []},
        "search_catalog": lambda p, a: {"hits": [{"namespace": "gld_sales", "table": "fct_orders"}]},
        "describe_table": lambda p, a: {
            "schema": {
                "fields": [
                    {"name": n, "type": t}
                    for n, t in [("order_id", "long"), ("customer", "string"), ("amount", "double")]
                ]
            }
        },
        "run_sql": sql,
    }
    for name, fn in fakes.items():
        t = mcp.TOOLS[name]
        monkeypatch.setitem(mcp.TOOLS, name, mcp.Tool(t.name, t.title, t.description, t.min_role, t.input_schema, fn))
    yield
    get_settings.cache_clear()


def test_real_model_finds_the_table_queries_it_and_answers(lake):
    p = Principal(id="u1", username="ann", role="analyst")
    out = agent.run(p, [{"role": "user", "content": "Which customer has the highest total order amount?"}]).out()
    assert any(s["tool"] == "run_sql" and s["ok"] for s in out["steps"]), out
    assert "ann" in out["answer"].lower() and "14.5" in out["answer"], out
    assert out["proposals"] == [] or all(p["kind"] == "query" for p in out["proposals"])
