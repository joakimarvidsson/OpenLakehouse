"""The credit pipeline on rows recorded from the BIS: all countries since 2020, some since 2003, values unchanged."""

from __future__ import annotations

import csv
import datetime as dt
import io
import zipfile
from pathlib import Path

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_centralbanks import credit as mod
from openlakehouse_centralbanks.source import SourceError
from pyiceberg.catalog.sql import SqlCatalog
from test_centralbanks import Ctx, packed, unpacked

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/bis_statistics.zip") as z:
    FILES = {name: z.read(file) for name, (file, _) in mod.FILES.items()}
QUARTER = "lakehouse.gld_credit.fct_country_quarter"
COUNTRY = "lakehouse.gld_credit.dim_country"
NEWEST = f"SELECT * FROM {QUARTER} ORDER BY ALL"


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(files=FILES):
        names = {file: name for name, (file, _) in mod.FILES.items()}

        def answer(r: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=files[names[r.url.path.rsplit("/", 1)[1]]])

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def delivered(name: str, *starts: str) -> float:
    """The value of the row whose cells start with these, read without the code under test."""
    rows = [r for r in csv.reader(io.StringIO(unpacked(FILES[name]))) if all(map(str.startswith, r, starts))]
    ((*_, value, _),) = rows
    return float(value)


def edited(name: str, change) -> dict[str, bytes]:
    lines = unpacked(FILES[name]).splitlines(keepends=True)
    out = [change(line) for line in lines]
    assert out != lines
    return {**FILES, name: packed("".join(out))}


def test_figures_are_those_of_the_bis(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    (row,) = ctx.sql(
        f"SELECT * FROM {QUARTER} WHERE country_code = 'SWE' AND quarter_end = '2026-06-30'"  # noqa: S608
    ).to_pylist()
    for column, who, lender, value, unit in (
        ("households_pct_gdp", "H", "A", "M", "770"),
        ("companies_pct_gdp", "N", "A", "M", "770"),
        ("private_pct_gdp", "P", "A", "M", "770"),
        ("banks_pct_gdp", "P", "B", "M", "770"),
        ("government_pct_gdp", "G", "A", "N", "770"),
        ("government_market_pct_gdp", "G", "A", "M", "770"),
        ("total_usd_bn", "C", "A", "M", "USD"),
    ):
        assert row[column] == delivered("total_credit", "Q:", "SE:", who, lender, value, unit, "A:", "2026-Q2"), column
    assert row["households_service_pct"] == delivered("debt_service", "Q:", "SE:", "H:", "367", "2026-Q2")
    assert row["gap_pp"] == delivered("credit_gap", "Q:", "SE:", "P:", "A:", "C:", "770", "2026-Q2")
    before = delivered("total_credit", "Q:", "SE:", "P", "A", "M", "770", "A:", "2021-Q2")
    assert row["private_change_5y_pp"] == pytest.approx(row["private_pct_gdp"] - before, abs=0.06)
    assert row["quarter_start"] == dt.date(2026, 4, 1)
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_credit.rejects") == [(0,)]


def test_groups_are_not_countries(run):
    ctx = run()
    assert ctx.rows(f"SELECT country_code, country_name FROM {COUNTRY} WHERE is_group ORDER BY 1") == [
        ("ADVANCED", "Advanced economies"),
        ("ALL", "All reporting economies"),
        ("EMERGING", "Emerging market economies"),
        ("EMU", "Euro area"),
        ("G20", "G20 economies"),
    ]
    assert ctx.rows(
        f"SELECT count(*), bool_and(length(country_code) = 3), count(*) FILTER (has_debt_service) FROM {COUNTRY} "
        "WHERE NOT is_group"
    ) == [(43, True, 32)]
    assert ctx.rows(f"SELECT count(*) FROM {QUARTER} ANTI JOIN {COUNTRY} USING (country_code)") == [(0,)]


def test_other_units_and_rows_that_describe_a_series_are_left_out(run):
    assert "XDC: " in unpacked(FILES["total_credit"]) and "\n,SE: Sweden" in unpacked(FILES["total_credit"])
    ctx = run()
    kept = ctx.rows("SELECT DISTINCT frequency, left(unit, 3) FROM lakehouse.brz_credit.series_raw ORDER BY 2")
    assert kept == [("Q: Quarterly", "367"), ("Q: Quarterly", "770"), ("Q: Quarterly", "USD")]


def test_a_file_that_is_loaded_already_is_not_stored_again(run):
    count = "SELECT count(*) FROM lakehouse.brz_credit.series_raw"
    first = run()
    before, had = first.rows(count), first.rows(NEWEST)
    second = run()
    assert second.out[0].rows_out == 0 and second.rows(count) == before and second.rows(NEWEST) == had


def test_an_unknown_country_and_a_bad_quarter_are_set_aside(run):
    def change(line):
        if "SE: Sweden" in line and "2020-Q1" in line:
            return line.replace("SE: Sweden", "QQ: Atlantis")
        return line.replace(",2020-Q1,", ",2020-Q7,") if "NO: Norway" in line else line

    ctx = run(edited("debt_service", change))
    assert ctx.rows("SELECT area, reason, count(*) FROM lakehouse.slv_credit.rejects GROUP BY ALL ORDER BY 1") == [
        ("NO: Norway", "unreadable quarter", 3),
        ("QQ: Atlantis", "unknown country", 3),
    ]


@pytest.mark.parametrize(("name", "borrower"), [("total_credit", "H:"), ("total_credit", "C:"), ("credit_gap", "P:")])
def test_parts_that_are_not_the_whole_stop_the_run(run, name, borrower):
    had = run().rows(NEWEST)

    def change(line):
        cells = line.split(",")
        if cells[2].startswith(borrower) and cells[-3] >= "2020" and cells[-2] not in ("", "NaN"):
            cells[-2] = str(2 * float(cells[-2]))
        return ",".join(cells)

    head, *lines = unpacked(FILES[name]).splitlines(keepends=True)
    with pytest.raises(DataQualityError, match="do not fit together"):
        run({**FILES, name: packed(head + "".join(map(change, lines)))})
    assert Ctx(run.catalog, {}).rows(NEWEST) == had


def test_another_format_is_said_so(run):
    with pytest.raises(SourceError, match="another format"):
        run({**FILES, "credit_gap": packed("a,b\n1,2\n")})


def test_every_table_names_the_bis():
    assert all("Bank for International Settlements" in comment for _, comment in mod.GOLD.values())
