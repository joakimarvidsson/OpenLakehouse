"""The AI models pipeline on real rows of Epoch AI. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_aimodels import countries, source
from openlakehouse_aimodels import pipeline as mod
from openlakehouse_aimodels import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/ai_models.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_ai", dt.date(2026, 12, 27)
MODELS = "ai_models/all_ai_models.csv"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog):
        self.catalog, self.params, self.run_id, self.checks = catalog, {}, f"r{id(self)}", {}

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


class Site:
    """The files as the site has them: some alone, the others in archives with the results of other projects."""

    def __init__(self):
        self.files, self.asked = dict(FILES), []
        self.files["benchmark_data/other_external.csv"] = b"Model version,Score\nsecret,1\n"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/data/")
        self.asked.append(path)
        if path in self.files:
            return httpx.Response(200, content=self.files[path])
        folder = path.removesuffix(".zip").rsplit("/", 1)[-1] + "/"
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as packed:
            for name, body in self.files.items():
                if name.startswith(folder):
                    packed.writestr(name.removeprefix(folder), body)
        return httpx.Response(200, content=out.getvalue())

    def change(self, name: str, old: str, new: str) -> None:
        text = self.files[name].decode()
        assert old in text
        self.files[name] = text.replace(old, new, 1).encode()


def table(name: str) -> list[dict[str, str]]:
    csv.field_size_limit(10_000_000)
    return list(csv.DictReader(io.StringIO(FILES[name].decode())))


def run(catalog, site: Site | None = None, today: dt.date = TODAY) -> Ctx:
    ctx = Ctx(catalog)
    mod.ingest(ctx, httpx.MockTransport(site or Site()), 0)
    mod.refine(ctx)
    ctx.outcome = mod.build_gold(ctx, today)
    return ctx


def catalog(path) -> SqlCatalog:
    return SqlCatalog("t", uri=f"sqlite:///{path}/c.db", warehouse=f"file://{path}/wh")


@pytest.fixture(scope="module")
def gold(tmp_path_factory) -> Ctx:
    return run(catalog(tmp_path_factory.mktemp("ai")))


def test_every_check_passes_and_every_table_has_rows(gold):
    assert gold.checks and all(gold.checks.values()), gold.checks
    for ident in mod.GOLD:
        assert gold.rows(f"SELECT count(*) > 0 FROM lakehouse.{ident}") == [(True,)], ident


def test_a_model_has_its_maker_country_size_and_access(gold):
    ((organization, code, access, parameters, active, published),) = gold.rows(
        "SELECT organization, country_code, access, parameters, active_parameters, published_on "
        f"FROM {GOLD}.dim_model WHERE model = 'Mistral 5 Nano Preview'"
    )
    assert "Mistral AI" in organization and code == "FRA" and access == "open"
    assert parameters > active > 1e9 and published == dt.date(2026, 12, 17)


def test_every_score_finds_its_model_and_its_test(gold):
    assert gold.rows(
        f"SELECT count(*) FROM {GOLD}.fct_score s LEFT JOIN {GOLD}.dim_model m USING (model) "
        f"LEFT JOIN {GOLD}.dim_benchmark b USING (benchmark) WHERE m.model IS NULL OR b.benchmark IS NULL"
    ) == [(0,)]
    ((n, tests),) = gold.rows(f"SELECT count(*), count(DISTINCT benchmark) FROM {GOLD}.fct_score")
    assert n > 1500 and tests == 14


def test_a_version_that_only_the_tests_know_has_a_row(gold):
    assert not any(r["Model"] == "GPT-4o (May 2024)" for r in table(MODELS))
    assert gold.rows(f"SELECT organization, access FROM {GOLD}.dim_model WHERE model = 'GPT-4o (May 2024)'") == [
        ("OpenAI", "closed")
    ]


def test_ranks_go_from_the_best_and_only_where_there_is_an_index(gold):
    best = max(table("benchmark_data/epoch_capabilities_index/eci_scores.csv"), key=lambda r: float(r["eci"]))
    assert gold.rows(f"SELECT model FROM {GOLD}.dim_model WHERE capability_rank = 1") == [(best["Model"],)]
    assert gold.rows(
        f"SELECT count(*) FROM {GOLD}.dim_model WHERE (capability_rank IS NULL) <> (capability_index IS NULL)"
    ) == [(0,)]


def test_open_models_are_behind_by_the_time_since_a_closed_one_was_as_good(gold):
    rows = {
        r["Model"]: (float(r["eci"]), r["date"])
        for r in table("benchmark_data/epoch_capabilities_index/eci_scores.csv")
    }
    ((model, months),) = gold.rows(
        f"SELECT model, months_behind_closed FROM {GOLD}.fct_frontier_month "
        "WHERE access = 'open' AND month = DATE '2026-11-01'"
    )
    first = min(
        day
        for name, (index, day) in rows.items()
        if index >= rows[model][0]
        and gold.rows(f"SELECT access FROM {GOLD}.fct_capability WHERE model = '{name}'") == [("closed",)]
    )
    assert months == pytest.approx((dt.date(2026, 11, 30) - dt.date.fromisoformat(first)).days / 30.44, abs=0.06)
    assert gold.rows(
        f"SELECT count(*) FROM {GOLD}.fct_frontier_month WHERE access = 'closed' AND months_behind_closed IS NOT NULL"
    ) == [(0,)]


def test_names_with_a_comma_stay_whole():
    ((found,),) = duckdb.sql(
        f"SELECT {sql.names(chr(39) + 'Trend Micro,Hikvision Co., Ltd.,MIT' + chr(39))}"
    ).fetchall()
    assert found == ["Trend Micro", "Hikvision Co., Ltd.", "MIT"]


def test_a_model_of_two_countries_counts_in_both(gold):
    ((usa, both),) = gold.rows(
        "SELECT (SELECT sum(models) FROM lakehouse.gld_ai.fct_country_year WHERE year = 2025), "
        f"(SELECT count(*) FROM {GOLD}.dim_model WHERE year(published_on) = 2025 AND country_code IS NOT NULL)"
    )
    assert usa > both


def test_every_country_has_a_code(gold):
    assert gold.checks["slv_ai.models: every country is known"]
    names = {c for r in table(MODELS) for c in r["Country (of organization)"].split(",") if c}
    names |= {r["Country"] for name in ("gpu_clusters.csv", "data_centers/data_centers.csv") for r in table(name)} - {
        ""
    }
    assert names - set(countries.CODES) <= countries.NO_COUNTRY
    assert gold.rows(f"SELECT DISTINCT country, country_code FROM {GOLD}.fct_cluster WHERE country = 'Malaysia'") == [
        ("Malaysia", "MYS")
    ]


def test_today_and_plans_are_kept_apart(gold):
    ((power, planned, state),) = gold.rows(
        f"SELECT power_mw, planned_power_mw, state_code FROM {GOLD}.dim_data_center WHERE data_center = 'Colossus 2'"
    )
    steps = sorted(
        (r["Date"], float(r["Power (MW)"]))
        for r in table("data_centers/data_center_timelines.csv")
        if r["Data center"] == "Colossus 2"
    )
    assert power == [p for day, p in steps if day <= TODAY.isoformat()][-1] and state == "TN"
    assert planned == max(p for _, p in steps) > power
    assert gold.rows(f"SELECT bool_and(is_planned = (seen_on > DATE '{TODAY}')) FROM {GOLD}.fct_data_center_step") == [
        (True,)
    ]
    ((together, month),) = gold.rows(
        f"SELECT (SELECT sum(power_mw) FROM {GOLD}.dim_data_center), "
        f"(SELECT power_mw FROM {GOLD}.fct_data_center_month WHERE month = DATE '2026-12-01')"
    )
    assert together == pytest.approx(month)


def test_chips_of_the_sales_find_their_hardware(gold):
    assert gold.rows(f"SELECT DISTINCT chip FROM {GOLD}.fct_chip_quarter WHERE hardware IS NULL") == [("H100/H200",)]
    assert gold.rows(f"SELECT DISTINCT hardware FROM {GOLD}.fct_chip_quarter WHERE chip = 'MI300X'") == [
        ("AMD Instinct MI300X",)
    ]
    assert gold.rows(f"SELECT count(*) FROM {GOLD}.fct_chip_quarter WHERE power_mw = 0 OR cost_usd = 0") == [(0,)]


def test_a_rumoured_round_of_funding_is_not_counted(gold):
    rounds = table("ai_companies/ai_companies_funding_rounds.csv")
    closed = [r for r in rounds if r["Status"] == "Closed" and r["Funding (equity)"] and r["Close date"]]
    assert len(closed) < len(rounds)
    assert gold.rows(f"SELECT count(*) FROM {GOLD}.fct_company_report WHERE measure = 'funding'") == [(len(closed),)]


def test_results_of_other_projects_and_names_of_people_are_never_stored(tmp_path):
    site = Site()
    out, rows = io.StringIO(), table(MODELS)
    writer = csv.DictWriter(out, [*rows[0], "Authors"])
    writer.writeheader()
    writer.writerows({**r, "Authors": "Ada Lovelace"} for r in rows)
    site.files[MODELS] = out.getvalue().encode()
    ctx = Ctx(catalog(tmp_path))
    mod.ingest(ctx, httpx.MockTransport(site), 0)
    ((files,),) = ctx.rows("SELECT list(DISTINCT file) FROM lakehouse.brz_ai.rows_raw")
    assert not [f for f in files if f.endswith("_external.csv")] and "benchmark_data/gpqa_diamond.csv" in files
    assert ctx.rows("SELECT count(*) FROM lakehouse.brz_ai.rows_raw WHERE record LIKE '%Lovelace%'") == [(0,)]


def test_a_file_with_another_format_stops_the_run_and_what_was_there_stays(tmp_path):
    cat, site = catalog(tmp_path), Site()
    before = run(cat).rows(f"SELECT count(*) FROM {GOLD}.dim_model")
    site.change("ml_hardware.csv", "Manufacturer", "Maker")
    with pytest.raises(source.SourceError, match="has no column Manufacturer"):
        run(cat, site)
    site = Site()
    del site.files["benchmark_data/gpqa_diamond.csv"]
    with pytest.raises(source.SourceError, match="has no file gpqa_diamond.csv"):
        run(cat, site)
    assert Ctx(cat).rows(f"SELECT count(*) FROM {GOLD}.dim_model") == before


def test_a_score_without_a_model_stops_the_run(tmp_path):
    site = Site()
    version = table("benchmark_data/gpqa_diamond.csv")[0]["Model version"]
    site.change("benchmark_data/gpqa_diamond.csv", version, "nobody-knows-it")
    with pytest.raises(DataQualityError, match="1 of .* scores belong to no model"):
        run(catalog(tmp_path), site)


def test_a_new_country_is_a_warning_and_has_no_code(tmp_path):
    site = Site()
    site.change(MODELS, "South Korea", "Atlantis")
    ctx = run(catalog(tmp_path), site)
    assert ctx.checks["slv_ai.models: every country is known"] is False


def test_a_second_run_gives_the_same(tmp_path):
    cat = catalog(tmp_path)
    assert run(cat).outcome.message == run(cat).outcome.message


def test_every_column_is_described_and_credits_the_source():
    for schema, comment, _, _ in mod.GOLD.values():
        assert all(f.doc for f in schema.fields) and "CC BY 4.0" in comment
