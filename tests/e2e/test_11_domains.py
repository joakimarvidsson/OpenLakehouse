"""Domain applications (ADR-0023, ADR-0119) against the running stack: Numerai Classic.

``numerai_medallion`` builds Bronze, Silver (validated, quarantined, de-duplicated) and per-era rank features in Gold.
Here it asks a test server for a few rows that were written by hand, because Numerai's terms do not allow passing its
data on. Training and batch scoring are tested on real exchange rates (``test_10_ml.py``). ``numerai_submit`` is refused
because submissions are disabled by default; the refusal is an audited failed run, and no upload path exists.
"""

from __future__ import annotations

import pytest
from openlakehouse_numerai.pipeline import FEATURES, SILVER

DOMAIN_CAPABILITY = "Numerai Classic: medallion on the tournament data, training, batch scoring"
SUBMISSION_CAPABILITY = "Numerai submissions"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


def step(run: dict, name: str) -> dict:
    return next(s for s in run["steps"] if s["name"] == name)


@pytest.fixture(scope="module")
def medallion(users) -> dict:
    eng = users["engineer"]
    return eng.assert_succeeded(
        eng.ok("POST", "/pipelines/numerai_medallion/runs", json={"params": {"dates": 3}})["id"]
    )


# --- registration -----------------------------------------------------------------------------------------------
def test_numerai_pipelines_are_listed_under_their_domain(users):
    listed = {p["name"]: p for p in users["viewer"].ok("GET", "/pipelines")}
    assert listed["numerai_medallion"]["domain"] == "numerai"
    assert listed["numerai_submit"]["domain"] == "numerai"
    assert [s["name"] for s in listed["numerai_medallion"]["steps"]] == [
        "ingest_bronze",
        "refine_silver",
        "build_features",
    ]


def test_capabilities_report_the_domain_and_the_refused_submissions(users):
    caps = {c["feature"]: c for c in users["viewer"].ok("GET", "/capabilities")}
    assert caps[DOMAIN_CAPABILITY]["status"] == "implemented" and caps[DOMAIN_CAPABILITY]["milestone"] == "M5"
    assert caps[SUBMISSION_CAPABILITY]["status"] == "partial"


# --- medallion ----------------------------------------------------------------------------------------------------
def test_the_newest_dates_become_ranks_with_their_target(users, medallion):
    a = users["analyst"]
    assert sql(
        a,
        "SELECT id, data_type, feature_round_apple, feature_old_signal, target "
        f"FROM lakehouse.{FEATURES} WHERE era = '2026-01-02' ORDER BY id",
    ) == [
        ["AAA US", "validation", 0.0, 0.0, 0.25],
        ["BBB US", "validation", 0.5, None, 0.5],
        ["CCC JP", "validation", 1.0, 1.0, 0.75],
    ]
    assert sql(a, f"SELECT data_type, count(*), count(target) FROM lakehouse.{FEATURES} GROUP BY 1 ORDER BY 1") == [
        ["live", 3, 0],
        ["validation", 9, 6],
    ]
    assert sql(a, f"SELECT count(*), count(DISTINCT (id, era)) FROM lakehouse.{SILVER}") == [[12, 12]]


def test_only_dates_without_a_target_are_downloaded_again(users, medallion):
    eng = users["engineer"]
    q = f"SELECT count(*), sum(feature_tall_tree), sum(target) FROM lakehouse.{FEATURES}"
    before = sql(eng, q)
    again = eng.assert_succeeded(
        eng.ok("POST", "/pipelines/numerai_medallion/runs", json={"params": {"dates": 3}})["id"]
    )
    assert step(again, "ingest_bronze")["rows_out"] == 6
    assert sql(eng, q) == before


def test_gold_is_listed_with_its_lineage(users, medallion):
    edges = users["viewer"].ok("GET", f"/catalog/tables/{FEATURES.replace('.', '/')}/lineage")["edges"]
    assert any(e["source"] == SILVER and e["target"] == FEATURES for e in edges), edges


# --- submissions are refused ---------------------------------------------------------------------------------------
def test_submission_attempts_are_engineer_only(users):
    for role in ("viewer", "analyst"):
        r = users[role].post("/pipelines/numerai_submit/runs", json={"params": {}})
        assert r.status_code == 403, (role, r.text)


def test_submission_is_refused_while_the_flag_is_off(users):
    run = users["engineer"].ok("POST", "/pipelines/numerai_submit/runs", json={"params": {"model_name": "e2e_numerai"}})
    done = users["engineer"].wait_run(run["id"], timeout=120)
    assert done["status"] == "failed"
    assert "disabled" in done["error"] and "nothing was sent" in done["error"], done["error"]
    assert step(done, "submit")["status"] == "failed"
    audit = users["admin"].ok("GET", "/audit", params={"limit": 500})
    events = [a for a in audit if a["action"] == "pipeline.run" and a["resource"] == "numerai_submit"]
    assert any(a["outcome"] == "allowed" for a in events), events


def test_submission_rejects_malformed_model_names_before_queueing(users):
    r = users["engineer"].post("/pipelines/numerai_submit/runs", json={"params": {"model_name": "Not A Model"}})
    assert r.status_code == 422, r.text
