"""The contracts pipeline on answers recorded from USAspending.gov: the fiscal years 2024 and 2025, figures unchanged.
``live.py`` asks the site itself."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_contracts import pipeline as mod
from openlakehouse_contracts import source, spending
from openlakehouse_contracts.transforms import written
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/us_contracts.zip") as z:
    ANSWERS = json.loads(z.read("answers.json"))
GOLD = "lakehouse.gld_contracts"
PARAMS = {"years": 2, "end_year": 2025}
NOTHING = {"page_metadata": {"hasNext": False}, "results": []}


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "contracts_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges, self.logs = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        self.logs.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


def served(answers, asked):
    def answer(r: httpx.Request) -> httpx.Response:
        question = json.loads(r.content)
        year = question["filters"]["time_period"][0]["end_date"][:4]
        key = f"{r.url.path.split('/search/')[1].strip('/')} {year} {question.get('page', 1)}"
        asked.append(key)
        return httpx.Response(200, json=answers.get(key, NOTHING))

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(answers=ANSWERS, **params):
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.asked = []
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, served(answers, ctx.asked), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


@pytest.fixture
def answers():
    return copy.deepcopy(ANSWERS)


def test_figures_are_those_of_the_site(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows(
        "SELECT place_code, place_name, kind, round(amount_usd / 1e9, 1), usd_per_person, change_1y_pct "
        f"FROM {GOLD}.fct_place_year JOIN {GOLD}.dim_place USING (place_code) WHERE fiscal_year = 2025 "
        "ORDER BY amount_usd DESC LIMIT 2"
    ) == [
        ("US-VA", "Virginia", "state", 120.6, 13975.06, 9.74),
        ("US-TX", "Texas", "state", 86.6, 2970.0, 46.05),
    ]
    assert ctx.rows(
        f"SELECT place_name, kind, state_code, country_code FROM {GOLD}.dim_place "
        "WHERE place_code IN ('KOR', 'US-DC', 'US-PR', 'BHS', 'USA') ORDER BY 1"
    ) == [
        ("Bahamas, The", "country", None, "BHS"),
        ("District of Columbia", "state", "DC", "USA"),
        ("Korea, South", "country", None, "KOR"),
        ("Puerto Rico", "territory", "PR", "USA"),
    ]
    # Sixteen registrations of one company.
    assert ctx.rows(
        f"SELECT company, count(*), round(sum(amount_usd) / 1e9, 1) FROM {GOLD}.fct_company_year "
        f"JOIN {GOLD}.dim_company USING (uei) WHERE fiscal_year = 2025 GROUP BY 1 ORDER BY 3 DESC LIMIT 1"
    ) == [("LOCKHEED MARTIN", 16, 68.7)]
    assert ctx.rows(
        f"SELECT sector, industry_name, share_pct FROM {GOLD}.fct_industry_year JOIN {GOLD}.dim_industry "
        "USING (industry_code) WHERE fiscal_year = 2025 ORDER BY amount_usd DESC LIMIT 1"
    ) == [("Manufacturing", "Aircraft Manufacturing", 7.859)]


def test_the_same_money_by_agency_and_by_month(run):
    ctx = run()
    by_agency = f"SELECT round(sum(amount_usd) / 1e9), round(sum(share_pct)) FROM {GOLD}.fct_agency_year "
    assert ctx.rows(f"{by_agency} WHERE fiscal_year = 2025") == [(779, 100)]
    assert ctx.rows(f"SELECT min(month), max(month), count(*), bool_and(is_complete) FROM {GOLD}.fct_month") == [
        (dt.date(2023, 10, 1), dt.date(2025, 9, 1), 24, True)
    ]
    assert ctx.rows(f"SELECT round(so_far_usd / 1e9) FROM {GOLD}.fct_month WHERE month = DATE '2025-09-01'") == [(779,)]
    for fact, dim, key in (
        ("fct_place_year", "dim_place", "place_code"),
        ("fct_agency_year", "dim_agency", "agency_code"),
        ("fct_industry_year", "dim_industry", "industry_code"),
        ("fct_company_year", "dim_company", "uei"),
    ):
        assert ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact} ANTI JOIN {GOLD}.{dim} USING ({key})") == [(0,)], fact


def test_sums_without_a_code_are_set_aside(run):
    found = run().rows("SELECT dataset, reason, count(*) FROM lakehouse.slv_contracts.rejects GROUP BY 1, 2 ORDER BY 1")
    assert found == [("industry", "no code", 2), ("state", "no code", 1)]


def test_numbers_of_dun_and_bradstreet_are_not_kept(run, answers):
    for key, answer in answers.items():
        if "recipient" in key:
            for r in answer["results"]:
                assert r["code"] is None  # nor in the recorded answers
                r["code"] = "123456789"
    ctx = run(answers)
    kept = ctx.sql("SELECT * FROM lakehouse.brz_contracts.sums_raw WHERE dataset = 'company'").to_pylist()
    assert len(kept) == 600 and "123456789" not in str(kept)


def test_companies_only_since_the_governments_own_register(answers):
    for key in [k for k in answers if k.endswith(" 2024 1")]:
        answers[key.replace("2024", "2022")] = answers[key]
    asked = []
    with source.Site("http://x", source.CONTRACTS, served(answers, asked), 0) as site:
        assert {r["dataset"] for r in site.year(2022)} >= {"agency", "industry", "state", "country"}
    assert asked and not any("recipient" in key for key in asked)


def test_loading_again_replaces_a_year_and_keeps_the_others(run, answers):
    q = f"SELECT * EXCLUDE (is_complete) FROM {GOLD}.fct_agency_year ORDER BY 1, 2"
    first = run().rows(q)
    assert run().rows(q) == first
    for r in answers["spending_by_category/awarding_agency 2025 1"]["results"]:
        if r["code"] == "NASA":
            r["amount"] += 1e6
    again = run(answers, years=1)
    assert len(again.rows(q)) == len(first)
    changed = [a[0] for a, b in zip(again.rows(q), first, strict=True) if a[2] != b[2]]
    assert changed == ["NASA"]


def test_a_run_that_fails_leaves_gold_alone(run, answers):
    built = f"SELECT count(*), sum(amount_usd::DECIMAL(38, 2)) FROM {GOLD}.fct_place_year"
    before = run().rows(built)
    agencies = answers["spending_by_category/awarding_agency 2025 1"]
    agencies["results"] = [r for r in agencies["results"] if r["code"] != "DOD"]
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(answers)
    broken = copy.deepcopy(ANSWERS)
    for r in broken["spending_by_category/naics 2025 1"]["results"]:
        r["amount"] = "?"
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(broken)
    del broken["spending_by_geography 2024 1"]
    with pytest.raises(DataQualityError, match="nothing by state for 2024"):
        run(broken)
    assert Ctx(run.catalog, {}).rows(built) == before


def test_a_year_that_has_just_begun_can_be_empty(run, monkeypatch):
    monkeypatch.setattr(spending, "fiscal_year", lambda day: 2026)
    ctx = run(years=2, end_year=2026)
    assert ctx.rows(f"SELECT DISTINCT fiscal_year FROM {GOLD}.fct_agency_year") == [(2025,)]
    with pytest.raises(DataQualityError, match="for 2023"):
        run(years=3)
    with pytest.raises(DataQualityError, match="no contracts"):
        run(years=1, end_year=2026)


def test_a_year_that_has_only_months_of_zero_is_left_out(run, answers, monkeypatch):
    """As the site answered for the grants of the fiscal year 2027 in December 2026."""
    monkeypatch.setattr(spending, "fiscal_year", lambda day: 2026)
    months = [{"aggregated_amount": 0, "time_period": {"fiscal_year": "2026", "month": str(m)}} for m in range(1, 13)]
    answers["spending_over_time 2026 1"] = {"results": months}
    ctx = run(answers, years=2, end_year=2026)
    assert ctx.rows(f"SELECT DISTINCT fiscal_year FROM {GOLD}.fct_month") == [(2025,)]
    months[0]["aggregated_amount"] = 5.0
    with pytest.raises(DataQualityError, match="nothing by agency, country, industry, state for 2026"):
        run(answers, years=2, end_year=2026)


def test_a_year_is_complete_after_90_days():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE observations AS SELECT 'agency' AS dataset, y AS fiscal_year, 'DOD' AS code, 'x' AS name, "
        "10.0 * (y - 2023) AS amount_usd, 1 AS population, TIMESTAMPTZ '2026-12-26 12:00:00+00' AS _ingested_at "
        "FROM (VALUES (2024), (2025), (2026)) t(y)"
    )
    con.execute("INSERT INTO observations SELECT * REPLACE ('month' AS dataset, '1' AS code) FROM observations")
    con.execute(mod.sql.SUMS_SQL)
    # The third year ended 87 days ago.
    assert con.execute(
        "SELECT fiscal_year, is_complete, change_1y_pct FROM changes WHERE dataset = 'agency' ORDER BY 1"
    ).fetchall() == [(2024, True, None), (2025, True, 100.0), (2026, False, None)]


def test_a_year_without_a_large_agency_is_not_complete(run, answers):
    """The Department of Health had published nearly no grants for 2026 when the year was over for three months."""
    agencies = answers["spending_by_category/awarding_agency 2025 1"]["results"]
    army = next(r for r in agencies if r["code"] == "DOD")
    for r in agencies:
        r["code"] = "NEW" if r is army else r["code"]
    ctx = run(answers)
    assert ctx.checks["2025 has all large agencies"] is False
    assert "2025 is not complete: Department of Defense published nearly nothing for it" in ctx.logs
    complete = f"SELECT fiscal_year, bool_or(is_complete), count(change_1y_pct) FROM {GOLD}"
    assert ctx.rows(f"{complete}.fct_agency_year GROUP BY 1 ORDER BY 1") == [(2024, True, 0), (2025, False, 0)]
    months = f"SELECT fiscal_year, bool_or(is_complete) FROM {GOLD}.fct_month GROUP BY 1 ORDER BY 1"
    assert ctx.rows(months) == [(2024, True), (2025, False)]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("KOREA, SOUTH", "Korea, South"),
        ("BAHAMAS, THE", "Bahamas, The"),
        ("CONGO (KINSHASA)", "Congo (Kinshasa)"),
        ("GUINEA-BISSAU", "Guinea-Bissau"),
        ("SAINT HELENA, ASCENSION, AND TRISTAN DA CUNHA", "Saint Helena, Ascension, and Tristan da Cunha"),
        ("District Of Columbia", "District of Columbia"),
    ],
)
def test_names_are_written_as_people_do(name, expected):
    assert written(name) == expected


@pytest.mark.parametrize(
    "registered, company",
    [
        ("LOCKHEED MARTIN CORP", "LOCKHEED MARTIN"),
        ("THE BOEING COMPANY", "BOEING"),
        ("SAVANNAH RIVER NUCLEAR SOLUTIONS LLC", "SAVANNAH RIVER NUCLEAR SOLUTIONS"),
        ("W S DARLEY & CO", "W S DARLEY"),
        ("COMPASS GROUP, INC.", "COMPASS GROUP"),
    ],
)
def test_a_company_has_one_name(registered, company):
    con = duckdb.connect()
    con.execute(
        f"CREATE TABLE sums AS SELECT 'company' AS dataset, 'X' AS code, '{registered}' AS name, 1 AS fiscal_year"
    )
    assert con.execute(f"SELECT company FROM ({mod.sql.DIM_COMPANY_SQL})").fetchall() == [(company,)]


def test_an_unknown_format_is_an_error():
    for body in ("<html>maintenance</html>", "[]", '{"results": {}}', '{"results": [{"x": 1}]}'):
        page = httpx.MockTransport(lambda r, body=body: httpx.Response(200, text=body))
        with (
            source.Site("http://x", source.CONTRACTS, page, 0) as site,
            pytest.raises(source.SourceError, match="does not know"),
        ):
            list(site.year(2025))


def test_parameters():
    p = mod.pipeline.resolve_params({})
    assert p == {"years": 10, "end_year": None}
    assert mod.years(p, dt.date(2026, 9, 30)) == range(2017, 2027)
    assert mod.years(p, dt.date(2026, 10, 1)) == range(2018, 2028)
    assert mod.years({"years": 30, "end_year": 2010}) == range(2008, 2011)
    for bad in ({"years": 0}, {"years": 31}, {"end_year": 2007}, {"end_year": 2999}):
        with pytest.raises(ValueError, match="must be"):
            mod.pipeline.resolve_params(bad)
