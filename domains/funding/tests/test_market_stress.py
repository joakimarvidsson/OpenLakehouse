"""The stress index on the file of the OFR of 25 December 2026, unchanged (no copyright)."""

from __future__ import annotations

import datetime as dt
import zipfile

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_funding import market_stress as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_funding import FIXTURE, GOLD, Ctx

with zipfile.ZipFile(FIXTURE) as z:
    TEXT = z.read("fsi.csv").decode()


@pytest.fixture
def ctx(tmp_path):
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))


def load(ctx, text=TEXT):
    mod.ingest(ctx, httpx.MockTransport(lambda r: httpx.Response(200, text=text)), 0)
    return mod.build(ctx)


def test_the_days_and_how_rare_they_are(ctx):
    out = load(ctx)
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows(
        f"SELECT day, stress, main_cause, calmer_than_pct FROM {GOLD}.fct_market_stress_day WHERE stress_rank = 1"
    ) == [(dt.date(2008, 10, 10), 29.32, "Money for banks", 0.0)]
    ((day, stress, calmer, month, year),) = ctx.rows(
        "SELECT day, stress, calmer_than_pct, change_1m, change_1y "
        f"FROM {GOLD}.fct_market_stress_day ORDER BY day DESC LIMIT 1"
    )
    assert (day, stress) == (dt.date(2026, 12, 23), -2.255) and day.isoformat() in out.message
    known = {x.split(",")[0]: float(x.split(",")[1]) for x in TEXT.splitlines()[1:]}
    assert calmer == round(100 * sum(v > stress for v in known.values()) / len(known), 1)
    for change, before in ((month, "2026-11-23"), (year, "2025-12-23")):
        assert change == round(stress - known[max(d for d in known if d <= before)], 3)


def test_the_years(ctx):
    load(ctx)
    worst = ctx.rows(f"SELECT year, worst_day FROM {GOLD}.fct_market_stress_year ORDER BY highest_stress DESC LIMIT 1")
    assert worst == [(2008, dt.date(2008, 10, 10))]
    assert ctx.rows(f"SELECT count(*), min(year), max(year) FROM {GOLD}.fct_market_stress_year") == [(27, 2000, 2026)]


def test_a_part_that_is_new_stops_the_run(ctx):
    first, *rest = TEXT.splitlines()
    day, index, *parts = rest[-1].split(",")
    with pytest.raises(DataQualityError, match="away from it"):
        load(ctx, "\n".join([first, *rest[:-1], ",".join([day, str(float(index) + 1), *parts])]))
    lines = [x.split(",") for x in rest]
    # with the one day of the OFR that is short already
    short = [",".join([*x[:7], str(float(x[7]) - 1), *x[8:]]) for x in lines[:6]]
    with pytest.raises(DataQualityError, match="on 7 days"):
        load(ctx, "\n".join([first, *short, *rest[6:]]))
    with pytest.raises(SourceError, match="format"):
        load(ctx, "\n".join([first + ",Crypto", *rest]))
    with pytest.raises(SourceError, match="format"):
        load(ctx, "<html>maintenance</html>")


def test_a_file_that_lost_its_days_does_not_replace_them(ctx):
    load(ctx)
    lines = TEXT.splitlines()
    with pytest.raises(DataQualityError, match="are here"):
        load(ctx, "\n".join(lines[:3000]))
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_market_stress_day") == [(len(lines) - 1,)]
