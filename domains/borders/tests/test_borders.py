"""The borders pipeline on counts of eleven border crossings as they were on 2026-12-28. ``live.py`` asks the source."""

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
from openlakehouse_borders import pipeline as mod
from openlakehouse_borders import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/borders.zip") as z:
    TEXT = z.read("crossings.csv").decode()
ROWS = list(csv.DictReader(io.StringIO(TEXT)))
GOLD = "lakehouse.gld_borders"
WHEN = "Mon, 23 Nov 2026 20:29:03 GMT"
PEOPLE = {"Personal Vehicle Passengers", "Pedestrians", "Bus Passengers", "Train Passengers"}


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


def ingest(ctx: Ctx, body: str = TEXT, status: int = 200, when: str = WHEN, asked: list | None = None):
    def answer(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(request)
        return httpx.Response(status, content=body.encode(), headers={"Last-Modified": when})

    return mod.ingest(ctx, httpx.MockTransport(answer), 0)


def _new(folder) -> Ctx:
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh"))


@pytest.fixture
def ctx(tmp_path) -> Ctx:
    return _new(tmp_path)


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    ctx = _new(tmp_path_factory.mktemp("borders"))
    ingest(ctx)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    assert all(ctx.checks.values()), ctx.checks
    return ctx


def given(measures: set[str], since: str, until: str, **where: str) -> int:
    """Sum of the counts of the source, without the code of the pipeline."""
    return sum(
        int(r["value"] or 0)
        for r in ROWS
        if r["measure"] in measures and since <= r["date"][:7] <= until and all(r[k] == v for k, v in where.items())
    )


def test_the_last_12_months_of_a_port_and_its_change(built):
    ((until, people, trucks, change),) = built.rows(
        f"SELECT until_month::VARCHAR, people, trucks, people_change_1y_pct FROM {GOLD}.fct_port "
        "WHERE port = 'Laredo, Texas'"
    )
    now = given(PEOPLE, "2025-11", "2026-10", port_code="2304")
    before = given(PEOPLE, "2024-11", "2025-10", port_code="2304")
    assert (until, people) == ("2026-10-01", now) and change == pytest.approx(100 * (now / before - 1))
    assert trucks == given({"Trucks"}, "2025-11", "2026-10", port_code="2304") > 2_900_000


def test_ports_are_ranked_and_named_with_their_state(built):
    rows = built.rows(f"SELECT port, rank_people, rank_trucks FROM {GOLD}.fct_port ORDER BY rank_people")
    assert rows[0] == ("San Ysidro, California", 1, None)  # trucks take the crossing beside it
    assert [r[1] for r in rows] == list(range(1, len(rows) + 1))
    assert {"Eastport, Maine", "Eastport, Idaho"} <= {r[0] for r in rows}


def test_a_port_that_closed_and_one_without_a_state(built):
    ports = {
        code: rest
        for code, *rest in built.rows(
            f"SELECT port_code, port, state_code, is_open, latitude IS NULL FROM {GOLD}.dim_port"
        )
    }
    assert ports["0101"] == ["Portland, Maine", "ME", False, False]
    assert not any(r["state"] for r in ROWS if r["port_code"] == "3315")
    assert ports["3315"] == ["Chief Mountain Mt Poe, Montana", "MT", True, True]
    assert built.rows(f"SELECT count(*) FROM {GOLD}.fct_port WHERE port_code = '0101'") == [(0,)]


def test_a_year_that_is_not_over_is_compared_with_the_same_months(built):
    ((months, complete, people, change, since),) = built.rows(
        "SELECT months, is_complete, people, people_change_1y_pct, people_vs_2019_pct "
        f"FROM {GOLD}.fct_border_year WHERE year = 2026 AND country = 'Canada'"
    )
    now, before, old = (given(PEOPLE, f"{y}-01", f"{y}-10", border="US-Canada Border") for y in (2026, 2025, 2019))
    assert (months, complete, people) == (10, False, now)
    assert change == pytest.approx(100 * (now / before - 1)) and since == pytest.approx(100 * (now / old - 1))
    ((people, change),) = built.rows(
        f"SELECT people, people_change_1y_pct FROM {GOLD}.fct_border_year WHERE year = 2025 AND country = 'Canada'"
    )
    assert people == given(PEOPLE, "2025-01", "2025-12", border="US-Canada Border") and change < 0


def test_the_ports_of_a_month_are_the_whole_border(built):
    assert built.rows(
        f"SELECT count(*) FROM (SELECT country_code, month, sum(people) AS people, sum(trucks) AS trucks "
        f"FROM {GOLD}.fct_port_month GROUP BY ALL) p JOIN {GOLD}.fct_border_month b USING (country_code, month) "
        "WHERE p.people IS DISTINCT FROM b.people OR p.trucks IS DISTINCT FROM b.trucks"
    ) == [(0,)]
    ((parts, cars),) = built.rows(
        "SELECT count(*) FILTER (people <> coalesce(people_in_cars, 0) + coalesce(pedestrians, 0) "
        "+ coalesce(people_in_buses, 0) + coalesce(people_in_trains, 0)), sum(cars) "
        f"FROM {GOLD}.fct_border_month"
    )
    assert parts == 0 and cars == given({"Personal Vehicles"}, "1996-01", "2026-10")
    assert built.out.message.startswith("10 months of 2026: ") and "million entries from Mexico" in built.out.message


def test_every_table_joins_its_ports(built):
    for j in mod.pipeline.joins:
        if j.to == mod.PORT:
            assert built.rows(
                f"SELECT count(*) FROM lakehouse.{j.table} ANTI JOIN lakehouse.{j.to} USING ({j.column})"
            ) == [(0,)]


def test_counts_that_did_not_change_are_not_read_again(ctx):
    asked: list[httpx.Request] = []
    n = ingest(ctx, asked=asked).rows_out
    assert n == len(ROWS) and "if-modified-since" not in asked[0].headers
    assert "$limit=5000000" in str(asked[0].url.copy_with(raw_path=asked[0].url.raw_path.replace(b"%24", b"$")))
    assert ingest(ctx, "", 304, asked=asked).rows_out == 0 and asked[1].headers["if-modified-since"] == WHEN
    assert ingest(ctx).rows_out == 0  # a mirror that does not know the header
    shorter = "".join(TEXT.splitlines(True)[:-5])
    assert ingest(ctx, shorter, when="Tue, 22 Dec 2026 20:00:00 GMT").rows_out == n - 5
    assert ctx.rows("SELECT count(*), count(DISTINCT version) FROM lakehouse.brz_borders.crossings_raw") == [(n - 5, 1)]


def _without(month: str) -> str:
    return "".join(x for x in TEXT.splitlines(True) if f",{month}-01T" not in x)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (TEXT.replace(",Trucks,", ",Lorries,", 1), "Lorries"),
        (TEXT.replace(",Texas,", ",Tejas,", 1), "Tejas"),
        (TEXT + TEXT.splitlines(True)[-1], "1 are there twice"),
        (_without("2015-03"), "1 months are missing"),
        (re.sub(r",Trucks,\d+", ",Trucks,-1", TEXT, count=1), "1 counts are no numbers"),
    ],
)
def test_wrong_counts_stop_the_run(ctx, text, problem):
    ingest(ctx, text)
    with pytest.raises(DataQualityError, match=problem):
        mod.refine(ctx)


def test_a_newest_month_with_few_ports_is_a_warning(ctx):
    lines = TEXT.splitlines(True)
    ingest(ctx, "".join(x for x in lines if ",2026-10-01T" not in x or "San Ysidro" in x))
    mod.refine(ctx)
    assert ctx.warnings == {"the newest month has most ports"}


@pytest.mark.parametrize(
    ("body", "status", "problem"),
    [("a,b\n1,2\n", 200, "another form"), (TEXT.splitlines(True)[0], 200, "is empty"), ("", 404, "HTTP 404")],
)
def test_a_source_in_another_form_is_told(ctx, body, status, problem):
    with pytest.raises(source.SourceError, match=problem):
        ingest(ctx, body, status)
