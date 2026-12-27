"""A model that answers yes or no, on real small business loans: trained, warned about, scored and served (ADR-0173)."""

from __future__ import annotations

import json

import pytest

LOANS = "gld_loans.fct_loan"
KNOWN = "program,state_code,business_type,amount_usd,interest_rate_pct,jobs"


@pytest.fixture(scope="module")
def loans(users) -> None:
    if users["analyst"].get("/catalog/tables/gld_loans/fct_loan").status_code != 200:
        eng = users["engineer"]
        eng.assert_succeeded(eng.ok("POST", "/pipelines/loans_medallion/runs", json={"params": {}})["id"])


def train(users, name: str, features: str, family: str = "lightgbm") -> dict:
    eng = users["engineer"]
    params = {
        "feature_table": LOANS,
        "target": "is_charged_off",
        "features": features,
        "where": "is_paid_out = true and approved_on < '2020-01-01'",
        "time_column": "approved_on",
        "entity_column": "lender_id",
        "test_fraction": 0.4,
        "model_family": family,
        "hyperparams": '{"num_boost_round": 40}' if family == "lightgbm" else "{}",
        "model_name": name,
    }
    run = eng.assert_succeeded(eng.ok("POST", "/pipelines/train_tabular/runs", json={"params": params})["id"])
    return json.loads(run["steps"][0]["message"])


@pytest.fixture(scope="module")
def model(users, loans, suffix) -> dict:
    return train(users, f"e2e_fails_{suffix}", KNOWN)


def test_it_is_measured_as_a_yes_no_question(users, model):
    assert 0 < model["test_auc"] < 0.9 and 0 < model["test_base_rate"] < 0.3 and "gives_answer_away" not in model
    run = users["viewer"].ok("GET", f"/ml/runs/{model['mlflow_run_id']}")
    assert run["params"]["task"] == "classification" and "is_paid_out" in run["params"]["where"]
    assert run["metrics"]["test_brier"] < 0.25


def test_it_is_checked_on_newer_loans(users, model):
    eng, name = users["engineer"], model["model_name"]
    params = {"model_name": name, "version": model["model_version"], "where": "is_paid_out = true"}
    run = eng.assert_succeeded(eng.ok("POST", "/pipelines/check_model/runs", json={"params": params})["id"])
    out = json.loads(run["steps"][0]["message"])
    assert out["new_rows"] > 0 and out["status"] != "no new rows"
    q = f"SELECT status, advice, new_rows FROM lakehouse.gld_ml.model_checks WHERE model_name = '{name}'"
    ((status, advice, rows),) = users["analyst"].ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]
    assert (status, advice, int(rows)) == (out["status"], out["advice"], out["new_rows"])
    listed = next(m for m in users["viewer"].ok("GET", "/ml/models") if m["name"] == name)
    assert json.loads(listed["versions"][0]["tags"]["olh.check"])["status"] == status


def test_the_platform_picks_the_kind_of_model(users, loans, suffix):
    out = train(users, f"e2e_best_{suffix}", KNOWN, family="best")
    tried = [f for f in out["compared"] if f != "average"]
    assert out["model_family"] == tried[0] and {"lightgbm", "xgboost", "catboost", "random-forest"} <= set(tried)
    run = users["viewer"].ok("GET", f"/ml/runs/{out['mlflow_run_id']}")
    assert run["params"]["model_family"] == tried[0]


def test_it_is_asked_about_one_loan(users, model):
    analyst, path = users["analyst"], f"/ml/models/{model['model_name']}"
    form = {i["name"]: i for i in analyst.ok("GET", f"{path}/inputs")["inputs"]}
    assert set(form) == set(KNOWN.split(",")) and form["amount_usd"]["low"] < form["amount_usd"]["high"]
    state = form["state_code"]["values"][0]
    known = {"state_code": state.lower(), "amount_usd": "50,000"}
    out = analyst.ok("POST", f"{path}/ask", json={"case": known})
    assert 0 < out["low"] <= out["answer"] <= 1 and 0 < out["usual"] < 1
    assert {e["input"]: e["value"] for e in out["effects"]} == {"state_code": state, "amount_usd": "50,000"}
    assert set(out["not_given"]) == set(KNOWN.split(",")) - set(known)
    assert out["answer"] == analyst.ok("POST", f"{path}/ask", json={"case": known})["answer"]
    wrong = analyst.post(f"{path}/ask", json={"case": {"state_code": "Atlantis"}})
    assert wrong.status_code == 422 and "has never seen state_code" in wrong.text
    assert users["viewer"].post(f"{path}/ask", json={"case": known}).status_code == 403
    assert analyst.post("/ml/models/no_such_model/ask", json={"case": known}).status_code == 404


def test_it_is_scored_and_served_with_text(users, model):
    name = model["model_name"]
    eng = users["engineer"]
    eng.ok("POST", f"/ml/models/{name}/promote", json={"version": model["model_version"]})
    params = {"model_name": name, "where": "state_code = 'DE'"}
    eng.assert_succeeded(eng.ok("POST", "/pipelines/batch_inference/runs", json={"params": params})["id"])
    q = f"SELECT count(*), min(prediction), max(prediction) FROM lakehouse.gld_ml.predictions_{name}"
    ((n, low, high),) = eng.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]
    assert int(n) > 100 and 0 <= float(low) < float(high) <= 1
    loan = {"program": "7a", "state_code": "PR", "business_type": None, "amount_usd": 50_000, "jobs": 3}
    asked = {"instances": [{**loan, "interest_rate_pct": 9.5}, {**loan, "interest_rate_pct": None, "state_code": "ZZ"}]}
    out = users["analyst"].ok("POST", f"/ml/models/{name}/predict", json=asked)
    assert out["task"] == "classification" and all(0 < p["prediction"] < 1 for p in out["predictions"])
    bad = users["analyst"].post(
        f"/ml/models/{name}/predict", json={"instances": [{**loan, "interest_rate_pct": "high"}]}
    )
    assert bad.status_code == 422 and "interest_rate_pct" in bad.text


def test_a_column_that_is_filled_in_afterwards_is_named(users, loans, suffix):
    out = train(users, f"e2e_leak_{suffix}", KNOWN + ",charged_off_usd")
    assert out["test_auc"] > 0.95 and out["gives_answer_away"] == "charged_off_usd"
    models = {m["name"]: m for m in users["viewer"].ok("GET", "/ml/models")}
    version = models[f"e2e_leak_{suffix}"]["versions"][0]
    assert version["tags"]["olh.gives_answer_away"] == "charged_off_usd" and version["metrics"]["test_auc"] > 0.95


def test_a_filter_that_does_not_fit_is_refused(users, loans):
    params = {"feature_table": LOANS, "target": "is_charged_off", "where": "1=1; drop table x"}
    r = users["engineer"].post("/pipelines/train_tabular/runs", json={"params": params})
    assert r.status_code == 422 and "where" in r.text
