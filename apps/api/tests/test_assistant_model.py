"""Workspace assistant against a real local model (ADR-0030).

Runs only when OLH_ASSISTANT_TEST_URL points at an OpenAI-compatible endpoint (for example a local Ollama:
``OLH_ASSISTANT_TEST_URL=http://127.0.0.1:11434/v1 OLH_ASSISTANT_TEST_MODEL=qwen2.5-coder:1.5b``). Each question's
suggested SQL must be valid and, when executed in DuckDB on a small fixture lakehouse, return the expected answer.
"""

from __future__ import annotations

import os

import duckdb
import pytest
from openlakehouse import assistant

URL = os.environ.get("OLH_ASSISTANT_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set OLH_ASSISTANT_TEST_URL to run against a real model")

SCHEMA = {
    ("gld_markets", "fct_daily_features"): [
        ("symbol", "string"),
        ("trade_date", "date"),
        ("close", "double"),
        ("volume", "long"),
    ],
    ("gld_sales", "fct_orders"): [("order_id", "long"), ("customer", "string"), ("amount", "double")],
}


@pytest.fixture
def lake(monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_URL", URL)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", os.environ.get("OLH_ASSISTANT_TEST_MODEL", "qwen2.5-coder:7b"))
    get_settings.cache_clear()
    monkeypatch.setattr(assistant, "list_all_tables", lambda: list(SCHEMA))
    monkeypatch.setattr(assistant, "load_columns", lambda ns, t: SCHEMA[(ns, t)])
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS lakehouse")
    con.execute("CREATE SCHEMA lakehouse.gld_markets; CREATE SCHEMA lakehouse.gld_sales")
    con.execute(
        "CREATE TABLE lakehouse.gld_markets.fct_daily_features AS SELECT * FROM (VALUES "
        "('AAA', DATE '2026-01-02', 10.0, 100), ('AAA', DATE '2026-01-03', 12.0, 300), "
        "('BBB', DATE '2026-01-02', 50.0, 1000), ('BBB', DATE '2026-01-03', 54.0, 500)) "
        "t(symbol, trade_date, close, volume)"
    )
    con.execute(
        "CREATE TABLE lakehouse.gld_sales.fct_orders AS SELECT * FROM (VALUES "
        "(1, 'ann', 10.0), (2, 'bob', 25.5), (3, 'ann', 4.5)) t(order_id, customer, amount)"
    )
    yield con
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What is the average close price for each symbol?", {("AAA", 11.0), ("BBB", 52.0)}),
        ("Total order amount per customer", {("ann", 14.5), ("bob", 25.5)}),
        ("How many orders are there?", {(3,)}),
    ],
)
def test_real_model_answers_are_valid_and_correct(lake, question, expected):
    out = assistant.generate_sql(question, [], "duckdb")
    assert out["valid"], out
    rows = lake.execute(out["sql"]).fetchall()
    got = {tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in rows}
    assert got == expected, out["sql"]
