"""The currencies pipeline on rows recorded from the BIS: all countries since 2020, some since 2012, values
unchanged."""

from __future__ import annotations

import csv
import datetime as dt
import io
import zipfile
from pathlib import Path

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_centralbanks import currencies as mod
from openlakehouse_centralbanks.source import SourceError
from pyiceberg.catalog.sql import SqlCatalog
from test_centralbanks import Ctx, packed, unpacked

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/bis_statistics.zip") as z:
    FILES = {name: z.read(file) for name, (file, _) in mod.FILES.items()}
GOLD = "lakehouse.gld_currencies"
RATES = f"SELECT * FROM {GOLD}.fct_currency_month ORDER BY ALL"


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


def delivered(area: str, period: str, collection: str = "A") -> float:
    """What a dollar costs, read without the code under test."""
    rows = csv.DictReader(io.StringIO(unpacked(FILES["us_dollar"])))
    (value,) = [
        r["OBS_VALUE:Observation Value"]
        for r in rows
        if r["REF_AREA:Reference area"].startswith(f"{area}:")
        and r["TIME_PERIOD:Time period or range"] == period
        and r["COLLECTION:Collection"].startswith(f"{collection}:")
    ]
    return float(value)


def edited(name: str, change) -> dict[str, bytes]:
    lines = unpacked(FILES[name]).splitlines(keepends=True)
    out = [change(line) for line in lines]
    assert out != lines
    return {**FILES, name: packed("".join(out))}


def test_figures_are_those_of_the_bis(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    ((per_usd, end, month, year, five),) = ctx.rows(
        "SELECT per_usd, per_usd_end, change_1m_pct, change_1y_pct, change_5y_pct "
        f"FROM {GOLD}.fct_currency_month WHERE currency_code = 'SEK' AND month = '2026-11-01'"
    )
    now = delivered("SE", "2026-11")
    assert (per_usd, end) == (now, delivered("SE", "2026-11", "E"))
    for change, before in ((month, "2026-10"), (year, "2025-11"), (five, "2021-11")):
        assert change == pytest.approx(100 * (delivered("SE", before) / now - 1), abs=0.006)
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_currencies.rejects") == [(0,)]


def test_each_currency_is_there_once(run):
    ctx = run()
    ((rows, currencies),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT currency_code) FROM {GOLD}.fct_currency_month WHERE month = '2026-09-01'"
    )
    assert rows == currencies > 100
    assert ctx.rows(
        f"SELECT currency_code, country_code FROM {GOLD}.dim_currency "
        "WHERE currency_code IN ('EUR', 'USD', 'DKK', 'AUD') ORDER BY 1"
    ) == [("AUD", "AUS"), ("DKK", "DNK"), ("EUR", "EMU"), ("USD", "USA")]
    ((paying,),) = ctx.rows(f"SELECT countries FROM {GOLD}.dim_currency WHERE currency_code = 'EUR'")
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_country WHERE currency_code = 'EUR' AND NOT is_group") == [
        (paying,)
    ]
    assert paying >= 21


def test_a_new_unit_is_no_gain(run):
    """Venezuela took six zeros off in October 2021."""
    rows = run().rows(
        "SELECT month, per_usd, change_1m_pct, change_1y_pct "
        f"FROM {GOLD}.fct_currency_month WHERE currency_code = 'VEF' AND month >= '2021-01-01' ORDER BY 1"
    )
    by_month = {m: (rate, one, year) for m, rate, one, year in rows}
    before, after = by_month[dt.date(2021, 9, 1)], by_month[dt.date(2021, 11, 1)]
    assert before[0] > 1e5 * after[0]
    assert before[2] < 0  # it lost value in the year before
    assert all(year is None for m, (_, _, year) in by_month.items() if dt.date(2021, 11, 1) <= m < dt.date(2022, 9, 1))
    assert by_month[dt.date(2023, 1, 1)][2] < 0
    assert max(one for _, one, _ in by_month.values() if one is not None) < 400


def test_effective_rates_are_by_country_and_only_of_all_partners(run):
    ctx = run()
    ((real, change, own, n),) = ctx.rows(
        "SELECT m.real_index, m.real_change_1y_pct, m.real_vs_10y_pct, "
        f"(SELECT avg(real_index) FROM {GOLD}.fct_country_month WHERE country_code = 'SWE' "
        "AND month > '2016-11-01') FROM "
        f"{GOLD}.fct_country_month m WHERE m.country_code = 'SWE' AND m.month = '2026-11-01'"
    )
    assert real == 93.81 and change == pytest.approx(-4.51)
    assert own == pytest.approx(100 * (real / n - 1), abs=0.06)
    # Less than ten years of history: nothing to compare with
    assert ctx.rows(
        f"SELECT count(*), count(real_vs_10y_pct) FROM {GOLD}.fct_country_month WHERE country_code = 'FIN' "
        "AND month = '2026-11-01'"
    ) == [(1, 0)]


def test_days_and_quarters_are_left_out(run):
    ctx = run()
    kinds = {r[0] for r in ctx.rows("SELECT DISTINCT left(frequency, 1) FROM lakehouse.brz_currencies.rates_raw")}
    assert kinds == {"M", "A"}
    assert "D: Daily" in unpacked(FILES["us_dollar"]) and "Q: Quarterly" in unpacked(FILES["us_dollar"])


def test_every_row_has_its_country_and_currency(run):
    ctx = run()
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_currency_month ANTI JOIN {GOLD}.dim_currency USING (currency_code)"
    ) == [(0,)]
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_country_month ANTI JOIN {GOLD}.dim_country USING (country_code)"
    ) == [(0,)]
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.dim_country WHERE currency_code IS NULL OR length(country_code) <> 3 "
        "AND NOT is_group"
    ) == [(0,)]


def test_a_file_that_is_loaded_already_is_not_stored_again(run):
    first = run()
    count = "SELECT count(*) FROM lakehouse.brz_currencies.rates_raw"
    before, had = first.rows(count), first.rows(RATES)
    second = run()
    assert second.out[0].rows_out == 0 and second.rows(count) == before and second.rows(RATES) == had


def test_an_unknown_country_and_a_bad_value_are_set_aside(run):
    def change(line):
        if "SE: Sweden" in line and "2020-03" in line:
            return line.replace("SE: Sweden", "QQ: Atlantis")
        return line.replace(",2020-04,", ",2020-4x,") if "NO: Norway" in line else line

    ctx = run(edited("us_dollar", change))
    assert ctx.rows("SELECT area, reason, count(*) FROM lakehouse.slv_currencies.rejects GROUP BY 1, 2 ORDER BY 1") == [
        ("NO: Norway", "unreadable period", 2),
        ("QQ: Atlantis", "unknown country", 2),
    ]


def test_years_that_do_not_fit_stop_the_run(run):
    had = run().rows(RATES)

    def change(line):
        cells = line.split(",")
        if cells[0].startswith("A:") and cells[3].startswith("A:") and cells[5] not in ("", "NaN"):
            cells[5] = str(2 * float(cells[5]))
        return ",".join(cells)

    with pytest.raises(DataQualityError, match="do not fit together"):
        run(edited("us_dollar", change))
    assert Ctx(run.catalog, {}).rows(RATES) == had


def test_another_format_is_said_so(run):
    with pytest.raises(SourceError, match="another format"):
        run({**FILES, "effective": packed("a,b\n1,2\n")})
    with pytest.raises(SourceError, match="cannot be read"):
        run({**FILES, "effective": b"<html>Sorry</html>"})


def test_every_column_is_explained():
    for schema, comment in mod.GOLD.values():
        assert "Bank for International Settlements" in comment
        assert all(f.doc for f in schema.fields)
