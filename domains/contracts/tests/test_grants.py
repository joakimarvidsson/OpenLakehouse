"""The grants pipeline on answers recorded from USAspending.gov: the fiscal years 2024 and 2025, figures unchanged.
``live.py`` asks the site itself."""

from __future__ import annotations

import copy
import json
import zipfile
from pathlib import Path

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_contracts import grants as mod
from openlakehouse_contracts import pipeline as contracts
from pyiceberg.catalog.sql import SqlCatalog
from test_contracts import NOTHING, PARAMS, Ctx

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/us_grants.zip") as z:
    ANSWERS = json.loads(z.read("answers.json"))
GOLD = "lakehouse.gld_grants"
MEDICAID = "spending_by_geography 2025 1 93.778"


def served(answers):
    def answer(r: httpx.Request) -> httpx.Response:
        question = json.loads(r.content)
        filters = question["filters"]
        assert filters["award_type_codes"] == ["02", "03", "04", "05"]
        what = r.url.path.split("/search/")[1].strip("/")
        year = filters["time_period"][0]["end_date"][:4]
        key = " ".join([what, year, str(question.get("page", 1)), *filters.get("program_numbers", [])])
        return httpx.Response(200, json=answers.get(key, NOTHING))

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(answers=ANSWERS):
        ctx = Ctx(cat, PARAMS)
        first, *others = mod.pipeline.steps
        first.fn(ctx, served(answers), 0)
        for step in others:
            step.fn(ctx)
        return ctx

    go.catalog = cat
    return go


def test_a_state_has_its_grants_with_and_without_medicaid(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    places = f"FROM {GOLD}.fct_place_year JOIN {GOLD}.dim_place USING (place_code) WHERE fiscal_year = 2025"
    assert ctx.rows(
        "SELECT place_name, round(amount_usd / 1e9, 1), round(medicaid_usd / 1e9, 1), round(other_usd / 1e9, 1) "
        f"{places} ORDER BY amount_usd DESC LIMIT 2"
    ) == [("California", 171.8, 107.8, 64.0), ("New York", 111.7, 60.8, 50.9)]
    assert ctx.rows(
        f"SELECT place_name, round(usd_per_person), round(other_usd_per_person) {places} AND kind = 'state' "
        "AND state_code <> 'DC' ORDER BY other_usd_per_person DESC LIMIT 2"
    ) == [("Alaska", 11350.0, 7959.0), ("North Dakota", 5029.0, 3686.0)]
    assert ctx.rows(
        f"SELECT place_name, country_code, state_code, medicaid_usd, amount_usd = other_usd {places} "
        "AND kind = 'country' ORDER BY amount_usd DESC LIMIT 1"
    ) == [("Kenya", "KEN", None, None, True)]


def test_programmes_and_who_gets_them(run):
    ctx = run()
    assert ctx.rows(
        f"SELECT program_name, round(amount_usd / 1e9, 1), size_rank, change_1y_pct FROM {GOLD}.fct_program_year "
        f"JOIN {GOLD}.dim_program USING (program_code) WHERE fiscal_year = 2025 AND size_rank <= 2 ORDER BY 3"
    ) == [
        ("Grants to States for Medicaid", 666.1, 1, 8.33),
        ("Highway Planning and Construction", 67.1, 2, 7.2),
    ]
    assert ctx.rows(
        f"SELECT recipient_name FROM {GOLD}.fct_recipient_year JOIN {GOLD}.dim_recipient USING (uei) "
        "WHERE fiscal_year = 2025 AND size_rank = 1"
    ) == [("HEALTH CARE SERVICES, CALIFORNIA DEPARTMENT OF",)]


def test_every_way_to_add_them_up_gives_the_same(run):
    ctx = run()
    total = f"SELECT round(sum(amount_usd) / 1e9) FROM {GOLD}"
    assert ctx.rows(f"{total}.fct_agency_year WHERE fiscal_year = 2025") == [(1244,)]
    assert ctx.rows(f"{total}.fct_month WHERE fiscal_year = 2025") == [(1244,)]
    for fact, dim, key in (
        ("fct_place_year", "dim_place", "place_code"),
        ("fct_agency_year", "dim_agency", "agency_code"),
        ("fct_program_year", "dim_program", "program_code"),
        ("fct_recipient_year", "dim_recipient", "uei"),
    ):
        assert ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact} ANTI JOIN {GOLD}.{dim} USING ({key})") == [(0,)], fact


def test_people_have_no_names_and_nothing_of_dun_and_bradstreet_is_kept(run):
    answers = copy.deepcopy(ANSWERS)
    for key in [k for k in answers if "recipient" in k]:
        for r in answers[key]["results"]:
            assert r["code"] is None  # nor in the recorded answers
            r["code"] = "123456789"
    ctx = run(answers)
    kept = ctx.sql("SELECT * FROM lakehouse.brz_grants.sums_raw WHERE dataset = 'recipient'").to_pylist()
    assert len(kept) == 600 and "123456789" not in str(kept)
    assert ctx.rows("SELECT name, reason FROM lakehouse.slv_grants.rejects WHERE dataset = 'recipient'") == [
        ("REDACTED DUE TO PII", "no code")
    ]


def test_medicaid_that_does_not_add_up_leaves_gold_alone(run):
    built = f"SELECT count(*), sum(amount_usd::DECIMAL(38, 2)) FROM {GOLD}.fct_place_year"
    before = run().rows(built)
    answers = copy.deepcopy(ANSWERS)
    answers[MEDICAID]["results"] = [r for r in answers[MEDICAID]["results"] if r["shape_code"] != "CA"]
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(answers)
    del answers[MEDICAID]
    with pytest.raises(DataQualityError, match="nothing by medicaid for 2025"):
        run(answers)
    assert Ctx(run.catalog, {}).rows(built) == before


def test_grants_and_contracts_do_not_share_tables():
    ours = {t for p in (mod.pipeline, contracts.pipeline) for s in p.steps for t in s.outputs}
    assert len(ours) == sum(len(s.outputs) for p in (mod.pipeline, contracts.pipeline) for s in p.steps)
