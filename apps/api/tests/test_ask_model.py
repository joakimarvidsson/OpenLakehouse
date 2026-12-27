"""Asking a trained model about one case (ADR-0180), on real loans of the evaluation lake."""

from __future__ import annotations

from dataclasses import replace

import pytest
from openlakehouse import agent, ask_model, evals
from openlakehouse.security import Principal
from test_agent import env  # noqa: F401 — the agent test fixture

ANALYST = Principal(id="1", username="ana", role="analyst")


@pytest.fixture(scope="module")
def lake() -> evals.Lake:
    return evals.Lake(trained=True)


@pytest.fixture
def read(lake):
    def run(sql: str):
        got = lake.run_sql(ANALYST, {"sql": sql})
        return got["columns"], got["rows"]

    return run


def by_amount(rows):
    """Bigger loans fail less, and those in Guam more. Not from the data, so that each effect is known here."""
    return [0.3 - min(r["amount_usd"], 1e6) / 1e7 + (0.1 if r["state_code"] == "GU" else 0) for r in rows]


def test_what_is_not_known_is_averaged_over_real_rows(lake, read):
    calls = []

    def predict(rows):
        calls.append(len(rows))
        return by_amount(rows)

    out = ask_model.ask(lake.LOAN_MODEL, {"State_Code": "gu", "amount_usd": "$50,000"}, read, predict)
    assert out["answer"] == pytest.approx(0.395) and out["low"] == out["high"] == pytest.approx(0.395)
    assert out["not_given"] == ["jobs"] and max(calls) <= ask_model.MOST_AT_ONCE
    effects = {e["input"]: e for e in out["effects"]}
    _, rows = read("SELECT avg(CASE WHEN state_code = 'GU' THEN 0.1 ELSE 0 END) FROM lakehouse.gld_loans.fct_loan")
    assert effects["state_code"]["value"] == "GU" and 0 < effects["state_code"]["change"] <= 0.1
    assert effects["state_code"]["change"] == pytest.approx(0.1 - float(rows[0][0]), abs=0.03)
    assert "39.5%" in out["summary"] and "Not given: jobs" in out["summary"] and "68%" in out["summary"]
    assert "worse" in " ".join(out["notes"])
    assert out == ask_model.ask(lake.LOAN_MODEL, {"state_code": "GU", "amount_usd": 50_000}, read, by_amount)


def test_a_case_that_is_known_in_full_is_asked_once(lake, read):
    first = []

    def predict(rows):
        first.append(rows[0])
        return by_amount(rows)

    out = ask_model.ask(lake.LOAN_MODEL, {"state_code": "GU", "amount_usd": 1e5, "jobs": 3}, read, predict)
    assert first[0] == {"state_code": "GU", "amount_usd": 1e5, "jobs": 3.0}
    assert out["low"] is None and out["not_given"] == [] and "Not given" not in out["summary"]
    assert next(e for e in out["effects"] if e["input"] == "jobs")["change"] == pytest.approx(0)


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ({"state_code": "Atlantis"}, "has never seen state_code 'Atlantis'.*GU"),
        ({"colour": "red"}, "colour is no input.*state_code, amount_usd, jobs"),
        ({"is_charged_off": True}, "is what it predicts"),
        ({"amount_usd": "a lot"}, "amount_usd must be a number"),
        ({"amount_usd": True}, "amount_usd must be a number"),
        ({"jobs": None}, "say something about the case"),
    ],
)
def test_what_the_model_cannot_know_is_refused(lake, read, case, error):
    with pytest.raises(ValueError, match=error):
        ask_model.ask(lake.LOAN_MODEL, case, read, by_amount)


def test_a_number_beyond_what_it_learned_from_is_named(lake, read):
    out = ask_model.ask(lake.LOAN_MODEL, {"jobs": 2_000_000}, read, by_amount)
    assert any("jobs is outside what the model has seen" in n for n in out["notes"])


def test_a_choice_between_labels(lake, read):
    t = replace(
        lake.LOAN_MODEL,
        yes_no=False,
        target="outcome",
        labels=("paid", "failed", "sold"),
        metrics={"test_accuracy": 0.81, "test_most_common": 0.7},
    )

    def predict(rows):
        return [{"paid": 0.2, "failed": 0.5 + x, "sold": 0.3 - x} for x in (y / 10 for y in by_amount(rows))]

    out = ask_model.ask(t, {"state_code": "GU", "amount_usd": 50_000}, read, predict)
    assert out["label"] == "failed" and out["answer"] == pytest.approx(0.5395) and out["yes_no"]
    assert [c["label"] for c in out["chances"]] == ["failed", "sold", "paid"]
    assert sum(c["chance"] for c in out["chances"]) == pytest.approx(1)
    assert "for the chance that outcome is failed" in out["summary"]
    assert (
        "Next come sold 26.1%; paid 20.0%." in out["summary"]
        and "right for 81%; always saying the most common" in out["how_good"]
    )
    assert next(e for e in out["effects"] if e["input"] == "state_code")["change"] > 0
    assert ask_model.overview(t)["predicts"] == "outcome, one of paid; failed; sold"


def test_only_the_rows_it_learned_from_stand_in(lake, read):
    t = replace(lake.LOAN_MODEL, where="state_code = 'GU'")
    seen = set()

    def predict(rows):
        seen.update(r["state_code"] for r in rows)
        return by_amount(rows)

    ask_model.ask(t, {"jobs": 3}, read, predict)
    assert seen == {"GU"}
    with pytest.raises(ValueError, match="no rows"):
        ask_model.ask(replace(t, where="jobs < 0"), {"jobs": 3}, read, predict)


def test_a_form_knows_what_each_input_can_be(lake, read):
    found = {i["name"]: i for i in ask_model.inputs(lake.LOAN_MODEL, read)}
    assert found["state_code"]["kind"] == "text" and "GU" in found["state_code"]["values"]
    amount = found["amount_usd"]
    assert amount["kind"] == "number" and 0 < amount["low"] < amount["typical"] < amount["high"]


def test_labels_are_read_from_the_version():
    tags = {"olh.feature_table": "gld_x.y", "olh.target": "kind", "olh.task": "categories", "olh.labels": '["a", "b"]'}
    assert ask_model.pick(summary(tags=tags)).labels == ("a", "b")
    for broken in ("{", '{"a": 1}', ""):
        assert ask_model.pick(summary(tags={**tags, "olh.labels": broken})).labels == ()


def summary(**version):
    tags = {"olh.feature_table": "gld_loans.fct_loan", "olh.target": "is_charged_off", "olh.task": "classification"}
    base = {"status": "READY", "tags": tags, "params": {"features": "jobs,state_code"}, "metrics": {}}
    return {
        "name": "m",
        "aliases": {"champion": "1", "challenger": "3"},
        "versions": [{"version": v, **base, **version} for v in (3, 2, 1)],
    }


def test_the_promoted_version_answers_or_else_the_newest():
    assert (ask_model.pick(summary()).version, ask_model.pick(summary()).promoted) == (1, True)
    assert ask_model.pick(summary(), 2).version == 2 and not ask_model.pick(summary(), 2).promoted
    assert ask_model.pick(summary() | {"aliases": {}}).version == 3
    assert ask_model.pick(summary(status="PENDING")) is None
    assert ask_model.pick(summary(tags={})) is None and ask_model.pick(summary(params={})) is None
    assert ask_model.pick(summary(tags=summary()["versions"][0]["tags"] | {"olh.check": "{broken"})).check == {}


def test_how_good_it_is_in_words(lake):
    assert "68%" in ask_model.how_good(lake.LOAN_MODEL)
    number = replace(lake.LOAN_MODEL, yes_no=False, metrics={"test_r2": 0.436, "test_rmse": 1234.5})
    assert "explained 44%" in ask_model.how_good(number) and "1,234" in ask_model.how_good(number)
    assert "no better than" in ask_model.how_good(replace(number, metrics={"test_r2": -0.2}))


def test_the_assistant_asks_only_when_there_is_a_model(monkeypatch, lake, control_db):
    def offered(text, role="analyst"):
        return {t["function"]["name"] for t in agent.tool_specs(Principal("1", "u", role), text)} & agent.MODEL_TOOLS

    question = "How likely is a loan of 50,000 dollars in Guam to fail?"
    monkeypatch.setattr(ask_model, "known", lambda: [])
    assert not offered(question)
    monkeypatch.setattr(ask_model, "known", lambda: [lake.LOAN_MODEL])
    assert offered(question) == agent.MODEL_TOOLS and not offered("List the tables")
    assert offered(question, "viewer") == {"list_trained_models"}
    said = agent._system(ANALYST, agent.tool_specs(ANALYST, question))
    assert "loans_that_fail: the chance that is_charged_off is true" in said and "call ask_model once" in said
    assert "ask_model" in agent.ROW_TOOLS


def test_without_mlflow_there_is_none(monkeypatch):
    monkeypatch.setattr(ask_model, "_seen", (0.0, []))
    assert ask_model.known() == []


def test_home_names_the_models_that_became_worse(monkeypatch, lake, env):  # noqa: F811
    from openlakehouse.routers import platform

    checks = {
        "fine": {"status": "fine"},
        "old": {"status": "worse", "advice": "Train it again.", "checked_at": "2026-12-27T05:00:00+00:00"},
        "beaten": {"status": "challenger better", "advice": "Look at it and promote it."},
        "never": {},
    }
    monkeypatch.setattr(
        ask_model, "known", lambda: [replace(lake.LOAN_MODEL, name=n, check=c) for n, c in checks.items()]
    )
    monkeypatch.setattr(platform, "principal_catalog", lambda p: type("C", (), {"list_namespaces": lambda s: []})())
    for state, wanted in (
        (
            "up",
            [
                ("warning", "Model old does worse on new rows: Train it again.", "/models"),
                ("info", "Model beaten has a better version: Look at it and promote it.", "/models"),
            ],
        ),
        ("down", []),
    ):
        service = {"name": "mlflow", "status": state, "detail": "gone"}
        monkeypatch.setattr(platform, "service_health", lambda service=service: [service])
        got = env["req"]("GET", "/overview", "viewer").json()["alerts"]
        assert [(a["level"], a["message"], a["link"]) for a in got if a.get("link")] == wanted
