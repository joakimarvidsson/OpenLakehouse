"""The population pipeline on a part of the UN's files of the edition of 2024: the world, two regions and eight
countries with everything, the other countries with their people only. ``live.py`` reads all of them."""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_population import pipeline as mod
from openlakehouse_population import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/un_population.zip") as z:
    FILES = {f"{name}.gz": z.read(name).decode() for name in z.namelist()}
MEDIUM, OTHERS, AGES = (source.FILES[k].format(edition=2024) for k in ("medium", "others", "ages"))
GOLD = "lakehouse.gld_population"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.warnings = {}, {}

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
        (self.warnings if warn_only else self.checks)[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


class Site:
    """The files of the UN, with changes to them."""

    def __init__(self):
        self.files, self.asked = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        self.asked.append(name)
        if name not in self.files:
            return httpx.Response(404, text="gone")
        text = self.files[name]
        written = {"last-modified": "Fri, 13 Dec 2024" if text == FILES.get(name) else "Mon, 28 Dec 2026"}
        return httpx.Response(200, content=gzip.compress(text.encode(), mtime=0), headers=written)


def _run(catalog, site: Site) -> Ctx:
    ctx = Ctx(catalog)
    ctx.first = mod.ingest(ctx, httpx.MockTransport(site), 0)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    assert all(ctx.checks.values()), ctx.checks
    return ctx


def _catalog(folder) -> SqlCatalog:
    return SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    return _run(_catalog(tmp_path_factory.mktemp("population")), Site())


@pytest.fixture
def make(tmp_path):
    catalog = _catalog(tmp_path)
    return lambda site: _run(catalog, site)


def given(file: str, code: str, year: int, variant: str = "Medium") -> list[dict[str, str]]:
    rows = csv.DictReader(io.StringIO(FILES[file]))
    return [r for r in rows if (r["ISO3_code"], r["Time"], r["Variant"]) == (code, str(year), variant)]


def test_people_are_counted_one_by_one(built):
    (row,) = given(MEDIUM, "NGA", 2050)
    ((population, births, forecast, low, high),) = built.rows(
        "SELECT population, births, is_forecast, population_low_95, population_high_95 "
        f"FROM {GOLD}.fct_area_year WHERE country_code = 'NGA' AND year = 2050"
    )
    assert population == round(1000 * float(row["TPopulation1July"])) == 359_185_556
    assert births == round(1000 * float(row["Births"])) and forecast
    limits = [given(OTHERS, "NGA", 2050, f"{end} 95 PI")[0]["TPopulation1July"] for end in ("Lower", "Upper")]
    assert [low, high] == [round(1000 * float(x)) for x in limits] and low < population < high


def test_the_forecast_begins_where_the_estimates_end(built):
    assert built.rows(
        f"SELECT is_forecast, min(year), max(year), count(population_low_95) > 0 FROM {GOLD}.fct_area_year "
        "WHERE country_code = 'JPN' GROUP BY 1 ORDER BY 1"
    ) == [(False, 1950, 2023, False), (True, 2024, 2100, True)]


def test_ages_give_the_shares(built):
    ages = {int(r["AgeGrpStart"]): float(r["PopTotal"]) for r in given(AGES, "JPN", 2025)}
    old, everybody = sum(v for a, v in ages.items() if a >= 65), sum(ages.values())
    working = sum(v for a, v in ages.items() if 15 <= a < 65)
    ((old_pct, for_100, parts),) = built.rows(
        "SELECT aged_65_pct, old_for_100_of_working_age, aged_under_15_pct + aged_15_to_64_pct + aged_65_pct "
        f"FROM {GOLD}.fct_area_year WHERE country_code = 'JPN' AND year = 2025"
    )
    assert old_pct == pytest.approx(100 * old / everybody, abs=0.006) and parts == pytest.approx(100, abs=0.02)
    assert for_100 == pytest.approx(100 * old / working, abs=0.06)
    ((total,),) = built.rows(f"SELECT sum(pct) FROM {GOLD}.fct_age_year WHERE country_code = 'JPN' AND year = 2025")
    assert total == pytest.approx(100, abs=0.2)


def test_one_row_for_each_area_says_when_it_peaks(built):
    rows = {
        r[0]: r[1:]
        for r in built.rows(
            "SELECT area, peak_year, is_past_peak, more_deaths_than_births_from, rank_2050, year_now "
            f"FROM {GOLD}.fct_area WHERE country_code IN ('JPN', 'IND', 'NGA') OR kind = 'world'"
        )
    }
    year = dt.date.today().year
    assert rows["Japan"] == (2009, True, 2005, 17, year)
    assert rows["India"][:2] == (2061, False) and rows["India"][3] == 1
    assert rows["Nigeria"][:3] == (2100, False, None)  # still growing at the end
    assert rows["World"][:4] == (2084, False, 2084, None)


def test_countries_have_their_region_and_no_region_holds_another(built):
    areas = {r[0]: r[1:] for r in built.rows(f"SELECT area, kind, subregion, region FROM {GOLD}.dim_area")}
    assert areas["Nigeria"] == ("country", "Western Africa", "Africa")
    assert areas["United States of America"] == ("country", None, "Northern America")  # has no parts
    assert "Americas" not in areas and "ADB region: Central and West Asia" not in areas
    ((countries, without),) = built.rows(
        f"SELECT count(*), count(*) FILTER (region IS NULL) FROM {GOLD}.dim_area WHERE kind = 'country'"
    )
    assert (countries, without) == (237, 0)


def test_scenarios_are_named_in_words(built):
    rows = dict(
        built.rows(f"SELECT scenario, population FROM {GOLD}.fct_scenario_year WHERE kind = 'world' AND year = 2100")
    )
    assert sorted(rows, key=rows.get) == [
        *("fewer births", "no migration", "most likely", "more births", "births per woman stay")
    ]


def test_every_fact_joins_its_area(built):
    for j in mod.pipeline.joins:
        if j.to == mod.AREA:
            query = f"SELECT count(*) FROM lakehouse.{j.table} f ANTI JOIN {GOLD}.dim_area d USING (area_code)"
            assert built.rows(query) == [(0,)]


def test_the_large_files_are_read_only_when_they_change(make):
    make(Site())
    site = Site()
    ctx = make(site)
    assert ctx.first.rows_out == 0 and "is here already" in ctx.first.message
    # One look at each name, and none at the files of this year if they are not there.
    assert [n for n in site.asked if "2024" in n] == [MEDIUM, OTHERS, AGES]
    changed = Site()
    changed.files[MEDIUM] = FILES[MEDIUM].replace("359185.556", "359185.999")
    assert make(changed).first.rows_out > 0
    assert ctx.rows(f"SELECT population FROM {GOLD}.fct_area_year WHERE country_code = 'NGA' AND year = 2050") == [
        (359_185_999,)
    ]


def test_a_newer_edition_is_taken_when_it_is_complete(make, monkeypatch):
    class Later(dt.date):
        @classmethod
        def today(cls):
            return cls(2027, 3, 1)

    monkeypatch.setattr(source.dt, "date", Later)
    site = Site()
    site.files[MEDIUM.replace("2024", "2026")] = FILES[MEDIUM]
    assert make(site).first.message.startswith("The edition of 2024")
    site.files |= {f.replace("2024", "2026"): FILES[f] for f in (OTHERS, AGES)}
    assert make(site).first.message.startswith("The edition of 2026")


def without(file: str, start: str, year: str) -> str:
    return "".join(x for x in FILES[file].splitlines(True) if not (x.startswith(start) and f",{year}," in x))


@pytest.mark.parametrize(
    ("file", "text", "error", "says"),
    [
        (MEDIUM, None, source.SourceError, "no edition since 2024"),
        (OTHERS, "<html>moved</html>", source.SourceError, "lacks the columns"),
        (MEDIUM, FILES[MEDIUM].replace("MedianAgePop", "MedianAge"), source.SourceError, "lacks the columns Median"),
        (MEDIUM, without(MEDIUM, "566,", "1999"), DataQualityError, "1 areas lack a year"),
        (MEDIUM, FILES[MEDIUM].replace("359185.556", "159185.556"), DataQualityError, "miss the world by a share"),
        (AGES, re.sub(r"(?m)^.*,65-69,.*\n", "", FILES[AGES]), DataQualityError, "the ages miss all people by"),
    ],
)
def test_a_file_that_lacks_something_stops_the_run(make, file, text, error, says):
    make(Site())
    site = Site()
    if text is None:
        del site.files[file]
    else:
        site.files[file] = text
    with pytest.raises(error, match=re.escape(says)):
        make(site)
