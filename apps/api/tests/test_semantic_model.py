"""Semantic search with a real embedding model (ADR-0049).

Runs only when OLH_ASSISTANT_TEST_URL points at an OpenAI-compatible endpoint with the embedding model pulled
(for example ``OLH_ASSISTANT_TEST_URL=http://127.0.0.1:11434/v1`` after ``ollama pull qwen3-embedding:0.6b``).
"""

from __future__ import annotations

import os

import pyarrow as pa
import pytest

URL = os.environ.get("OLH_ASSISTANT_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set OLH_ASSISTANT_TEST_URL to run against a real model")

TABLES = {
    "gld_sales.fct_orders": (
        "One row per customer order",
        [("customer_id", "Customer"), ("amount_eur", "Order value")],
    ),
    "slv_markets.bars": ("Daily OHLCV price bars per stock symbol", [("symbol", ""), ("close", "Closing price")]),
    "plt_ops.pipeline_runs": ("Pipeline run history", [("pipeline", ""), ("status", ""), ("duration_s", "")]),
    "gld_hr.employees": ("Current employees", [("employee_id", ""), ("department", ""), ("hired_on", "")]),
}
QUESTIONS = {
    "how much revenue did each client bring in": "gld_sales.fct_orders",
    "stock market closing prices": "slv_markets.bars",
    "which data pipelines failed and how long did they take": "plt_ops.pipeline_runs",
    "staff per team": "gld_hr.employees",
}


def test_real_embeddings_find_the_right_table(tmp_path, monkeypatch):
    from openlakehouse import semantic
    from openlakehouse.config import get_settings
    from pyiceberg.catalog.sql import SqlCatalog

    monkeypatch.setenv("OLH_ASSISTANT_URL", URL)
    monkeypatch.setenv(
        "OLH_ASSISTANT_EMBEDDING_MODEL", os.environ.get("OLH_ASSISTANT_TEST_EMBEDDING_MODEL", "qwen3-embedding:0.6b")
    )
    get_settings.cache_clear()
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    for ref, (comment, cols) in TABLES.items():
        ns = ref.split(".")[0]
        if (ns,) not in cat.list_namespaces():
            cat.create_namespace(ns)
        t = cat.create_table(ref, schema=pa.schema([(c, pa.string()) for c, _ in cols]))
        with t.transaction() as tx:
            tx.set_properties(comment=comment)
            with tx.update_schema() as us:
                for c, doc in cols:
                    if doc:
                        us.update_column(c, doc=doc)
    try:
        for q, want in QUESTIONS.items():
            top = semantic.search(cat, q, 1)[0]
            assert f"{top['namespace']}.{top['table']}" == want, (q, top)
    finally:
        get_settings.cache_clear()
