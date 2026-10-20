"""Plugin registration, parameter bounds and the submission gate (ADR-0023)."""

from __future__ import annotations

import pytest
from openlakehouse.config import Settings, get_settings
from openlakehouse.pipelines.execution import discover_pipelines
from openlakehouse_numerai import pipeline as medallion_mod
from openlakehouse_numerai import submission
from openlakehouse_numerai.submission import SubmissionRefused


class _Ctx:
    """The only StepContext surface the submission step uses."""

    def __init__(self, params: dict):
        self.params = params
        self.logged: list[tuple[str, str]] = []

    def log(self, message: str, level: str = "INFO") -> None:
        self.logged.append((level, message))


@pytest.fixture
def flag(monkeypatch):
    def set_flag(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("OLH_NUMERAI_SUBMISSIONS_ENABLED", raising=False)
        else:
            monkeypatch.setenv("OLH_NUMERAI_SUBMISSIONS_ENABLED", value)
        get_settings.cache_clear()

    yield set_flag
    get_settings.cache_clear()


def test_both_pipelines_are_registered_under_the_numerai_domain():
    found = discover_pipelines()
    assert found["numerai_medallion"].domain == "numerai"
    assert found["numerai_submit"].domain == "numerai"
    assert [s.name for s in found["numerai_medallion"].steps] == ["ingest_bronze", "refine_silver", "build_features"]


def test_submissions_are_disabled_by_default_in_settings(flag):
    flag(None)
    assert Settings().numerai_submissions_enabled is False


def test_submission_is_refused_while_the_flag_is_off(flag):
    flag(None)
    ctx = _Ctx({"model_name": "numerai_ret"})
    with pytest.raises(SubmissionRefused, match="disabled"):
        submission.submit(ctx)
    assert ctx.logged and ctx.logged[0][0] == "WARN"


@pytest.mark.parametrize("value", ["true", "1", "yes"])
def test_enabling_the_flag_still_refuses_because_no_upload_client_exists(flag, value):
    flag(value)
    assert Settings().numerai_submissions_enabled is True
    with pytest.raises(SubmissionRefused, match="no Numerai upload client"):
        submission.submit(_Ctx({"model_name": "numerai_ret"}))


@pytest.mark.parametrize("name", ["", "Numerai", "x; drop table", "1abc", "a" * 49])
def test_submit_rejects_malformed_model_names(name):
    with pytest.raises(ValueError):
        submission.pipeline.resolve_params({"model_name": name})


def test_a_valid_submit_request_is_still_refused_while_off(flag):
    flag(None)
    params = submission.pipeline.resolve_params({"model_name": "numerai_ret"})
    with pytest.raises(SubmissionRefused):
        submission.submit(_Ctx(params))


@pytest.mark.parametrize(
    "params",
    [
        {"n_stocks": 1},
        {"n_eras": 1},
        {"n_eras": 5, "n_live_eras": 4},
        {"n_features": 0},
        {"n_stocks": 5000, "n_eras": 2000},
        {"unknown": 1},
    ],
)
def test_medallion_refuses_out_of_bounds_parameters(params):
    with pytest.raises(ValueError):
        medallion_mod.medallion.resolve_params(params)


def test_medallion_defaults_are_valid():
    resolved = medallion_mod.medallion.resolve_params({})
    assert resolved["n_stocks"] == 60 and resolved["inject_errors"] is True
