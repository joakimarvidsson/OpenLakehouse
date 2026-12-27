"""The climate pipeline on real lines of the source: 18 counties and four states since 1895. ``live.py`` asks
the source."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_climate import pipeline as mod
from openlakehouse_climate import places, source
from openlakehouse_climate import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_climate.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name).decode() for name in z.namelist()}
GOLD = "lakehouse.gld_climate"
DAY = "20261207"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks = {}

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
    def __init__(self):
        self.files, self.sent = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[1]
        if not name:
            # The list has the files of other figures and other days too.
            others = [
                "climdiv-norm-tmpccy-v1.0.0-20261207",
                "climdiv-tmpccy-v1.0.0-20261106",
                "climdiv-tmpcdv-v1.0.0-20261207",
            ]
            return httpx.Response(200, text="".join(f'<a href="{n}">{n}</a>' for n in [*others, *self.files]))
        self.sent.append(name)
        return httpx.Response(200, text=self.files[name]) if name in self.files else httpx.Response(404)

    def edit(self, figure: str, old: str, new: str) -> None:
        name = f"climdiv-{figure}-v1.0.0-{DAY}"
        assert old in self.files[name]
        self.files[name] = self.files[name].replace(old, new, 1)


@pytest.fixture
def run(tmp_path):
    def go() -> Ctx:
        ctx = Ctx(go.catalog)
        ctx.out = [mod.ingest(ctx, httpx.MockTransport(go.site), wait_s=0), mod.refine(ctx), mod.build_gold(ctx)]
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> Ctx:
    """One run for the tests that only read."""
    folder = tmp_path_factory.mktemp("climate")
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh"))
    ctx.out = [mod.ingest(ctx, httpx.MockTransport(Site()), wait_s=0), mod.refine(ctx), mod.build_gold(ctx)]
    assert all(ctx.checks.values()), ctx.checks
    return ctx


def line(figure: str, start: str) -> list[float]:
    """The twelve values of a line as the source has them, read without the code of the plugin."""
    (found,) = [li for li in FILES[f"climdiv-{figure}-v1.0.0-{DAY}"].splitlines() if li.startswith(start)]
    return [float(v) for v in found[len(start) :].split()]


def test_from_download_to_gold(loaded):
    ctx = loaded
    counts = {t: ctx.rows(f"SELECT count(*) FROM lakehouse.{t}")[0][0] for t in mod.GOLD}
    # 131 years and 11 months; Alaska begins in 1925 and Hawaii in 1991.
    whole, alaska, hawaii = 131 * 12 + 11, 101 * 12 + 11, 35 * 12 + 11
    assert counts[mod.COUNTY_MONTH] == 14 * whole + 2 * alaska + 2 * hawaii
    assert counts[mod.STATE_MONTH] == 2 * whole + alaska + hawaii
    assert (counts[mod.USA_MONTH], counts[mod.USA_YEAR], counts[mod.COUNTY]) == (whole, 132, 18)
    assert ctx.out[2].message == f"{counts[mod.COUNTY_MONTH]} months of 18 counties, up to November 2026"

    # Cook County, July 1995, when the heat killed hundreds in Chicago
    ((name, state, mean, high, low, rain, drought),) = ctx.rows(
        "SELECT county, state_code, temperature_c, high_c, low_c, precipitation_mm, drought_index "
        f"FROM {GOLD}.fct_county_month WHERE county_code = '17031' AND month = DATE '1995-07-01'"
    )
    assert (name, state) == ("Cook, Illinois", "IL")
    july = [line(f"{f}cy", f"11031{code}1995")[6] for f, code in source.FIGURES.values()]
    assert (mean, high, low) == tuple(round((f - 32) * 5 / 9, 2) for f in july[:3])
    assert (rain, drought) == (round(july[3] * 25.4, 1), july[4])


def test_the_country_is_as_the_weather_agency_says(loaded):
    """NOAA: 2024 was the warmest year of the 48 states, 55.5 °F, with 31.6 inches of rain; 2012 was the second."""
    ctx = loaded
    top = ctx.rows(
        "SELECT year, round(temperature_c * 9 / 5 + 32, 1), round(precipitation_mm / 25.4, 1) "
        f"FROM {GOLD}.fct_usa_year WHERE warmest_rank <= 2 ORDER BY warmest_rank"
    )
    assert top[0] == (2024, 55.5, 31.6) and top[1][:2] == (2012, 55.3)
    ((whole, months, rank, warmer),) = ctx.rows(
        f"SELECT is_whole, months, warmest_rank, warmer_by_c FROM {GOLD}.fct_usa_year WHERE year = 2026"
    )
    assert (whole, months, rank) == (False, 11, None)
    # Compared month by month: without December the mean of the year itself says nothing.
    ((by_month,),) = ctx.rows(f"SELECT avg(warmer_by_c) FROM {GOLD}.fct_usa_month WHERE month >= DATE '2026-01-01'")
    assert warmer == pytest.approx(by_month, abs=0.01)
    columns = {f.name for f in ctx.catalog.load_table(mod.USA_MONTH).schema().fields}
    assert "dry_counties_pct" in columns and "drought_index" not in columns


def test_what_is_normal(loaded):
    ctx = loaded
    off = ctx.rows(
        "SELECT county_code, month(month), avg(warmer_by_c), avg(precipitation_pct) "
        f"FROM {GOLD}.fct_county_month WHERE year BETWEEN 1991 AND 2020 GROUP BY ALL "
        "HAVING abs(avg(warmer_by_c)) > 0.01 OR abs(avg(precipitation_pct) - 100) > 0.1"
    )
    assert off == []
    ((name, normal, since, warming, century, hottest),) = ctx.rows(
        "SELECT county, normal_temperature_c, first_year, warming_c_per_decade, warmer_than_last_century_c, "
        f"warmest_year FROM {GOLD}.fct_county_climate WHERE county_code = '02185'"
    )
    assert (name, since, century) == ("North Slope Borough, Alaska", 1925, None)
    assert normal < -8 and warming > 0.5 and hottest == 2019
    hawaii = ctx.rows(
        f"SELECT DISTINCT warming_c_per_decade, drought_index FROM {GOLD}.fct_county_climate c "
        f"JOIN {GOLD}.fct_county_month m USING (county_code) WHERE c.state_code = 'HI'"
    )
    assert hawaii == [(None, None)]  # too short for a trend, and without a drought index


def test_the_capital_is_no_county_of_maryland(loaded):
    ctx = loaded
    assert ctx.rows(
        f"SELECT DISTINCT county_code, county, state_code FROM {GOLD}.fct_county_year WHERE state_code = 'DC'"
    ) == [("11001", "District of Columbia", "DC")]
    assert ctx.rows(f"SELECT DISTINCT state_code FROM {GOLD}.fct_state_year ORDER BY 1") == [
        ("AK",),
        ("DE",),
        ("HI",),
        ("WY",),
    ]


def test_every_county_of_the_source_has_a_name():
    known = places.counties()
    assert len({c["place"] for c in known}) == len({c["county_code"] for c in known}) == len(known) == 3142
    assert {s for s in places.STATE_OF.values()} - {"US"} == {c["state_code"] for c in known} - {"DC"}


@pytest.mark.parametrize(
    ("index", "soil"),
    [
        (-4, "extreme drought"),
        (-3.99, "severe drought"),
        (-2, "moderate drought"),
        (-1, "mild drought"),
        (0, "about normal"),
    ]
    + [(1, "a little wet"), (2, "moderately wet"), (3.99, "very wet"), (4, "extremely wet"), (None, None)],
)
def test_what_a_drought_index_means(index, soil):
    assert duckdb.execute(f"SELECT {sql.soil('i')} FROM (SELECT ?::DOUBLE AS i)", [index]).fetchall() == [(soil,)]


def test_only_new_files_are_loaded(run):
    run()
    assert len(run.site.sent) == 10
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed" and run.site.sent == []
    # A month later all files have a new name.
    run.site.files = {name.replace(DAY, "20270106"): text for name, text in FILES.items()}
    ctx = run()
    assert len(run.site.sent) == 10
    assert ctx.rows(f"SELECT count(DISTINCT version) FROM lakehouse.{mod.RAW}") == [(10,)]


def test_files_of_two_days_are_not_mixed(run):
    name = f"climdiv-tmpccy-v1.0.0-{DAY}"
    run.site.files[name.replace(DAY, "20270106")] = run.site.files.pop(name)
    with pytest.raises(source.SourceError, match="just replacing its files"):
        run()


def test_a_file_in_another_format_stops_the_run(run):
    run.site.edit("tmpccy", "07001021895", "07001 021895")
    with pytest.raises(source.SourceError, match="another format"):
        run()
    run.site.files = {n: t for n, t in FILES.items() if "pdsi" not in n}
    with pytest.raises(source.SourceError, match="has no file climdiv-pdsicy"):
        run()


@pytest.mark.parametrize(
    ("edits", "why"),
    [
        ([("tmpccy", "07001021950  42.00", "07001021950  72.00")], "does not fit together"),
        ([("tmpccy", "07001021950", "07777021950")], "does not know|does not fit"),
    ],
)
def test_wrong_values_change_nothing(run, edits, why):
    before = run()
    kept = before.rows(f"SELECT round(sum(temperature_c), 2) FROM {GOLD}.fct_county_month")
    for figure, old, new in edits:
        start = old.split()[0][:11]
        (found,) = [li for li in run.site.files[f"climdiv-{figure}-v1.0.0-{DAY}"].splitlines() if li.startswith(start)]
        run.site.edit(figure, found, new.split()[0][:11] + (found[11:] if "777" in new else "  99.00" + found[18:]))
    run.site.files = {name.replace(DAY, "20270106"): text for name, text in run.site.files.items()}
    with pytest.raises(DataQualityError, match=why):
        run()
    assert before.rows(f"SELECT round(sum(temperature_c), 2) FROM {GOLD}.fct_county_month") == kept


def test_a_month_that_is_missing_stops_the_run(run):
    for figure, code in source.FIGURES.values():
        start = f"07001{code}1950"
        (found,) = [li for li in FILES[f"climdiv-{figure}cy-v1.0.0-{DAY}"].splitlines() if li.startswith(start)]
        missing = {"pcpn": "  -9.99", "pdsi": " -99.99"}.get(figure, " -99.90")
        run.site.edit(f"{figure}cy", found, start + missing + found[18:])
    with pytest.raises(DataQualityError, match="months missing"):
        run()


def test_dates_and_keys(loaded):
    ctx = loaded
    assert ctx.rows(f"SELECT min(month), max(month) FROM {GOLD}.fct_usa_month") == [
        (dt.date(1895, 1, 1), dt.date(2026, 11, 1))
    ]
    assert mod.pipeline.refresh and all(j.table.startswith("gld_climate.") for j in mod.pipeline.joins)
