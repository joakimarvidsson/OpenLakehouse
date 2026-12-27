"""A model that chooses one of several labels, on real small business loans: what kind of business asks for such a loan?
(ADR-0183)"""

from __future__ import annotations

import json

import pytest

LOANS = "gld_loans.fct_loan"
KNOWN = "program,state_code,amount_usd,interest_rate_pct,jobs"


@pytest.fixture(scope="module")
def model(users, suffix) -> dict:
    eng = users["engineer"]
    if users["analyst"].get("/catalog/tables/gld_loans/fct_loan").status_code != 200:
        eng.assert_succeeded(eng.ok("POST", "/pipelines/loans_medallion/runs", json={"params": {}})["id"])
    params = {
        "feature_table": LOANS,
        "target": "business_type",
        "features": KNOWN,
        "time_column": "approved_on",
        "entity_column": "lender_id",
        "model_family": "lightgbm",
        "hyperparams": '{"num_boost_round": 40}',
        "model_name": f"e2e_business_{suffix}",
    }
    run = eng.assert_succeeded(eng.ok("POST", "/pipelines/train_tabular/runs", json={"params": params})["id"])
    return json.loads(run["steps"][0]["message"])


@pytest.fixture(scope="module")
def labels(users, model) -> list[str]:
    models = {m["name"]: m for m in users["viewer"].ok("GET", "/ml/models")}
    return json.loads(models[model["model_name"]]["versions"][0]["tags"]["olh.labels"])


def test_it_is_measured_as_a_choice(users, model, labels):
    assert 0 < model["test_accuracy"] <= 1 and 0 < model["test_most_common"] <= 1 and len(labels) >= 2
    run = users["viewer"].ok("GET", f"/ml/runs/{model['mlflow_run_id']}")
    assert run["params"]["task"] == "categories" and run["metrics"]["test_log_loss"] > 0


def test_it_is_asked_about_one_loan(users, model, labels):
    case = {"state_code": "DE", "amount_usd": "50,000"}
    out = users["analyst"].ok("POST", f"/ml/models/{model['model_name']}/ask", json={"case": case})
    assert {c["label"] for c in out["chances"]} == set(labels) and out["label"] == out["chances"][0]["label"]
    assert sum(c["chance"] for c in out["chances"]) == pytest.approx(1)
    assert out["answer"] == pytest.approx(out["chances"][0]["chance"]) and out["label"] in out["summary"]


def test_it_is_scored_and_served(users, model, labels):
    name, eng = model["model_name"], users["engineer"]
    params = {"model_name": name, "version": model["model_version"], "where": "state_code = 'DE'"}
    eng.assert_succeeded(eng.ok("POST", "/pipelines/batch_inference/runs", json={"params": params})["id"])
    q = f"SELECT DISTINCT prediction FROM lakehouse.gld_ml.predictions_{name} WHERE probability BETWEEN 0 AND 1"
    rows = eng.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]
    assert rows and {r[0] for r in rows} <= set(labels)
    loan = {"program": "7a", "state_code": "DE", "amount_usd": 50_000, "interest_rate_pct": None, "jobs": 3}
    asked = {"version": model["model_version"], "instances": [loan]}
    (said,) = users["analyst"].ok("POST", f"/ml/models/{name}/predict", json=asked)["predictions"]
    assert said["prediction"] in labels and sum(said["probabilities"].values()) == pytest.approx(1)
