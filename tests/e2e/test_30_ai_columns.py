"""AI columns (ADR-0098) on the running stack, with the scripted model fixture that also serves test_17."""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("OLH_ASSISTANT_URL"), reason="no model for this stack")

SOURCE, OUTPUT = "sbx_e2e_ai.reviews", "sbx_e2e_ai.review_labels"
PARAMS = {
    "source": SOURCE,
    "key": "id",
    "columns": "review",
    "task": "classify",
    "options": "good, bad",
    "output": OUTPUT,
}


@pytest.fixture
def reviews(users):
    eng = users["engineer"]
    assert eng.post("/catalog/namespaces", json={"name": "sbx_e2e_ai"}).status_code in (201, 409)

    def sql(text):
        return eng.ok("POST", "/sql/execute", json={"sql": text})["rows"]

    for t in (SOURCE, OUTPUT):
        sql(f"DROP TABLE IF EXISTS lakehouse.{t}")
    sql(
        f"CREATE TABLE lakehouse.{SOURCE} AS SELECT * FROM "
        "(VALUES (1, 'The pen leaks'), (2, 'Love it'), (3, 'Fine ink')) t(id, review)"
    )
    yield sql
    for t in (SOURCE, OUTPUT):
        sql(f"DROP TABLE IF EXISTS lakehouse.{t}")


def test_rows_are_found_by_meaning(users, reviews):  # ADR-0099
    eng, ana, url = users["engineer"], users["analyst"], f"/catalog/tables/{SOURCE.replace('.', '/')}/search"
    r = ana.get(url, params={"q": "pen that leaks"})
    assert r.status_code == 409 and "AI columns" in r.json()["detail"]
    params = {"source": SOURCE, "key": "id", "columns": "review", "task": "embed"}
    try:
        run = eng.assert_succeeded(eng.ok("POST", "/pipelines/ai_columns/runs", json={"params": params})["id"])
        assert run["steps"][0]["rows_out"] == 3
        found = ana.ok("GET", url, params={"q": "pen that leaks", "limit": 2})
        assert found["columns"] == ["id", "review", "score"]
        assert found["rows"][0][:2] == [1, "The pen leaks"] and len(found["rows"]) == 2
    finally:
        reviews(f"DROP TABLE IF EXISTS lakehouse.{SOURCE}_search")


def test_labels_become_a_table_that_follows_the_source(users, reviews):
    eng = users["engineer"]
    assert users["analyst"].post("/pipelines/ai_columns/runs", json={"params": PARAMS}).status_code == 403
    assert eng.post("/pipelines/ai_columns/runs", json={"params": {**PARAMS, "options": "x"}}).status_code == 422

    tried = eng.ok("POST", "/assistant/ai-columns/preview", json={"params": PARAMS})
    assert [r["output"]["label"] for r in tried["rows"]] == ["bad", "good", "good"]

    def run():
        started = eng.ok("POST", "/pipelines/ai_columns/runs", json={"params": PARAMS})
        return eng.assert_succeeded(started["id"])["steps"][0]["rows_out"]

    assert run() == 3
    joined = f"SELECT r.id, l.label FROM lakehouse.{SOURCE} r JOIN lakehouse.{OUTPUT} l USING (id) ORDER BY id"
    assert users["analyst"].ok("POST", "/sql/execute", json={"sql": joined})["rows"] == [
        [1, "bad"],
        [2, "good"],
        [3, "good"],
    ]
    assert run() == 0  # nothing new
    reviews(f"INSERT INTO lakehouse.{SOURCE} VALUES (4, 'This one leaks too')")
    assert run() == 1
    assert reviews(f"SELECT label FROM lakehouse.{OUTPUT} WHERE id = 4") == [["bad"]]
