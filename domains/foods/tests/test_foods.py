"""The foods pipeline on 670 real foods of the source, as they were on 2026-12-28. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_foods import pipeline as mod
from openlakehouse_foods import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/foods.zip") as z:
    FILES = {name: z.read(name) for name in z.namelist()}
FOUNDATION = "fdc-datasets/FoodData_Central_foundation_food_csv_2026-10-29.zip"
STANDARD = "fdc-datasets/FoodData_Central_sr_legacy_food_csv_2018-04.zip"
SURVEY = "fdc-datasets/FoodData_Central_survey_food_csv_2024-10-31.zip"
GOLD = "lakehouse.gld_foods"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.warnings = {}, set()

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
        if warn_only and not passed:
            self.warnings.add(check)
        else:
            self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


def ingest(ctx: Ctx, files: dict[str, bytes] = FILES, broken: list[bytes] | None = None, asked: list | None = None):
    """``broken`` are answers for the first archive that come before the right one."""
    broken = list(broken or [])

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/")
        if asked is not None:
            asked.append(path)
        return httpx.Response(200, content=broken.pop(0) if path == FOUNDATION and broken else files[path])

    return mod.ingest(ctx, httpx.MockTransport(answer), 0)


def rewritten(archive: str, name: str, change) -> dict[str, bytes]:
    """The files with one table of an archive changed. ``change`` gives None to leave the table out."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(FILES[archive])) as old, zipfile.ZipFile(out, "w") as new:
        for member in old.namelist():
            text = old.read(member).decode()
            if member.endswith(f"/{name}"):
                text = change(text)
            if text is not None:
                new.writestr(member, text)
    return FILES | {archive: out.getvalue()}


def _new(folder) -> Ctx:
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh"))


@pytest.fixture
def ctx(tmp_path) -> Ctx:
    return _new(tmp_path)


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    ctx = _new(tmp_path_factory.mktemp("foods"))
    ingest(ctx)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    assert all(ctx.checks.values()) and not ctx.warnings, (ctx.checks, ctx.warnings)
    return ctx


def given(archive: str, name: str) -> list[dict[str, str]]:
    """A table of the source, without the code of the pipeline."""
    with zipfile.ZipFile(io.BytesIO(FILES[archive])) as z:
        member = next(n for n in z.namelist() if n.endswith(f"/{name}"))
        return list(csv.DictReader(io.StringIO(z.read(member).decode())))


def test_a_food_has_its_amounts_in_100_g_and_in_a_portion(built):
    ((food_id, kcal, protein, vitamin_c, portion, grams, portion_kcal, rich),) = built.rows(
        "SELECT food_id, energy_kcal, protein_g, vitamin_c_mg, portion, portion_g, portion_kcal, rich_in "
        f"FROM {GOLD}.fct_food WHERE food = 'Broccoli, raw' AND food_source = 'Standard reference'"
    )
    raw = {
        r["nutrient_id"]: float(r["amount"])
        for r in given(STANDARD, "food_nutrient.csv")
        if r["fdc_id"] == str(food_id)
    }
    assert (kcal, protein, vitamin_c) == (raw["1008"], raw["1003"], raw["1162"])
    assert (portion, grams) == ("1 cup chopped", 91) and portion_kcal == round(kcal * 0.91)
    assert rich == "Vitamin C, Vitamin K"
    ((amount, share, in_portion, share_portion, unit),) = built.rows(
        "SELECT amount_per_100g, day_share_per_100g_pct, amount_per_portion, day_share_per_portion_pct, unit "
        f"FROM {GOLD}.fct_food_nutrient WHERE food_id = {food_id} AND nutrient = 'Vitamin C'"
    )
    assert (amount, unit) == (89.2, "mg") and share == pytest.approx(89.2 / 90 * 100, abs=0.1)
    assert in_portion == pytest.approx(89.2 * 0.91) and share_portion == pytest.approx(share * 0.91, abs=0.1)


def test_the_survey_has_its_older_numbers_and_the_portions_that_people_eat(built):
    ((food_id, kcal, portion, grams),) = built.rows(
        f"SELECT food_id, energy_kcal, portion, portion_g FROM {GOLD}.fct_food "
        "WHERE food = 'Banana, raw' AND food_source = 'As people eat them'"
    )
    raw = {
        r["nutrient_id"]: float(r["amount"]) for r in given(SURVEY, "food_nutrient.csv") if r["fdc_id"] == str(food_id)
    }
    assert kcal == raw["208"]
    assert (portion, grams) == ("1 banana", 126)
    portions = dict(built.rows(f"SELECT portion, grams FROM {GOLD}.fct_portion WHERE food_id = {food_id}"))
    assert portions["usual amount"] == 126 and "Quantity not specified" not in portions


def test_a_nutrient_that_is_measured_in_several_ways_counts_once(built):
    foods = {r["fdc_id"] for r in given(FOUNDATION, "foundation_food.csv")}
    ways: dict[str, dict[str, float]] = {}
    for r in given(FOUNDATION, "food_nutrient.csv"):
        if r["fdc_id"] in foods and r["nutrient_id"] in {"1008", "2047", "2048"}:
            ways.setdefault(r["fdc_id"], {})[r["nutrient_id"]] = float(r["amount"])
    several = {food: w for food, w in ways.items() if {"2047", "2048"} <= set(w) and w["2047"] != w["2048"]}
    assert several
    kcal = dict(built.rows(f"SELECT food_id::VARCHAR, energy_kcal FROM {GOLD}.fct_food"))
    assert all(kcal[food] == pytest.approx(w.get("1008", w["2048"]), abs=0.001) for food, w in several.items())


def test_only_the_newest_analysis_of_a_food_and_no_samples(built):
    samples = {r["fdc_id"] for r in given(FOUNDATION, "food.csv") if r["data_type"] != "foundation_food"}
    old = {r["fdc_id"] for r in given(FOUNDATION, "food.csv")} - {
        r["fdc_id"] for r in given(FOUNDATION, "foundation_food.csv")
    }
    assert samples and old > samples
    ids = {i for (i,) in built.rows(f"SELECT food_id::VARCHAR FROM {GOLD}.fct_food")}
    assert not ids & old
    assert built.rows(
        f"SELECT count(*) FROM {GOLD}.fct_food WHERE food = 'Strawberries, raw' AND food_source LIKE 'Basic%'"
    ) == [(1,)]


def test_amounts_with_a_wrong_unit_are_left_out_after_bronze(built):
    # 100 g of a toddler drink with 370 mg of copper would be poison: the source means µg
    raw = built.rows(
        "SELECT amount FROM lakehouse.brz_foods.nutrient_raw WHERE fdc_id = '172294' AND nutrient_id = '1098'"
    )
    assert raw == [("370",)]
    ((copper, iron),) = built.rows(
        "SELECT count(*) FILTER (nutrient = 'Copper'), count(*) FILTER (nutrient = 'Iron') "
        f"FROM {GOLD}.fct_food_nutrient WHERE food_id = 172294"
    )
    assert (copper, iron) == (0, 1)


def test_brazil_nuts_are_far_too_much_selenium_and_salt_is_high_in_sodium(built):
    top = built.rows(
        f"SELECT food FROM {GOLD}.fct_food_nutrient WHERE nutrient = 'Selenium' ORDER BY amount_per_100g DESC LIMIT 1"
    )
    assert "brazil" in top[0][0].lower()
    assert built.rows(f"SELECT high_in FROM {GOLD}.fct_food WHERE food = 'Salt, table'") == [("Sodium",)]


def test_groups_count_all_foods_and_every_key_is_there(built):
    ((foods, in_groups, in_dim),) = built.rows(
        f"SELECT (SELECT count(*) FROM {GOLD}.fct_food), (SELECT sum(foods) FROM {GOLD}.fct_food_group), "
        f"(SELECT count(*) FROM {GOLD}.dim_food_group)"
    )
    assert foods == in_groups and in_dim > 100
    assert built.out.message.startswith(f"{foods:,} foods")


def test_only_new_archives_are_read_again(ctx):
    asked = []
    assert ingest(ctx, asked=asked).rows_out > 20_000 and len(asked) == 4
    before = ctx.rows("SELECT food_set, count(*) FROM lakehouse.brz_foods.food_raw GROUP BY 1 ORDER BY 1")
    asked.clear()
    assert ingest(ctx, asked=asked).rows_out == 0 and asked == ["download-datasets"]
    new = FOUNDATION.replace("2026-10-29", "2027-04-29")
    page = FILES["download-datasets"].replace(b"</body>", f'<a href="/{new}">zip</a></body>'.encode())
    asked.clear()
    assert ingest(ctx, FILES | {"download-datasets": page, new: FILES[FOUNDATION]}, asked=asked).rows_out > 0
    assert asked == ["download-datasets", new]
    assert ctx.rows("SELECT food_set, count(*) FROM lakehouse.brz_foods.food_raw GROUP BY 1 ORDER BY 1") == before


def test_an_archive_that_is_not_complete_is_asked_for_again(ctx):
    # One of the two servers of the source had an old copy without food.csv for weeks
    half = rewritten(FOUNDATION, "food.csv", lambda text: None)[FOUNDATION]
    asked = []
    assert ingest(ctx, broken=[half, half, half], asked=asked).rows_out > 0
    assert asked.count(FOUNDATION) == 4
    with pytest.raises(SourceError, match=r"is not complete: it has no food\.csv"):
        ingest(_again(ctx), broken=[half] * source.DOWNLOADS)


def _again(ctx: Ctx) -> Ctx:
    for name in mod.RAW.values():
        ctx.catalog.drop_table(name)
    return ctx


def test_another_form_of_the_source_stops_the_run(ctx):
    page = re.sub(rb'href="[^"]*survey_food_csv[^"]*"', b'href="#"', FILES["download-datasets"])
    with pytest.raises(SourceError, match="no archive any more for: survey"):
        ingest(ctx, FILES | {"download-datasets": page})
    renamed = rewritten(STANDARD, "food_nutrient.csv", lambda text: text.replace('"amount"', '"value"', 1))
    with pytest.raises(SourceError, match=r"food_nutrient\.csv has no column amount"):
        ingest(ctx, renamed)
    with pytest.raises(SourceError, match="another form"):
        ingest(ctx, FILES | {STANDARD: b"<html>"})


def test_foods_that_weigh_more_than_they_are_stop_the_run(ctx):
    def heavier(text: str) -> str:
        return re.sub(r'^("\d+","\d+","1051"),"[\d.]+"', r'\1,"150"', text, count=1, flags=re.M)

    ingest(ctx, rewritten(STANDARD, "food_nutrient.csv", heavier))
    with pytest.raises(DataQualityError, match="nutrients of 1 weigh more than the food"):
        mod.refine(ctx)
