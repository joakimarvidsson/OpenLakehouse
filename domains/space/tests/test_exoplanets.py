"""The planets of other stars on 78 lines of the NASA Exoplanet Archive of 2 January 2027, unchanged: the planets of 33
well-known stars. ``live.py`` asks for all of them."""

from __future__ import annotations

import csv
import datetime as dt

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_space import exoplanets as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_space import FILES, GOLD, Ctx

TEXT = FILES["TAP/sync"]
TODAY = dt.date(2027, 1, 2)


@pytest.fixture
def ctx(tmp_path):
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))


def load(ctx, text=TEXT):
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, text=text)

    mod.ingest(ctx, httpx.MockTransport(answer), 0, TODAY)
    assert asked == [{"query": mod.QUERY, "format": "csv"}]
    return mod.build(ctx)


def test_the_planets(ctx):
    out = load(ctx)
    assert all(ctx.checks.values()) and all(ctx.warnings.values()), (ctx.checks, ctx.warnings)
    assert ctx.rows(
        "SELECT star, discovery_year, method, found_by, radius_earths, mass_is, size_class, is_temperate, "
        f"distance_light_years, planets_in_system, is_disputed FROM {GOLD}.fct_exoplanet WHERE planet = 'Proxima Cen b'"
    ) == [
        ("Proxima Cen", 2016, "Radial Velocity", "European Southern Observatory", 1.02, "at least")
        + ("Earth-size or smaller", True, 4.24, 2, False)
    ]
    # 51 Peg b, the first around a star like the Sun: a Jupiter that is far too hot
    assert ctx.rows(
        f"SELECT discovery_year, size_class, is_temperate, year_days < 5 FROM {GOLD}.fct_exoplanet "
        "WHERE planet = '51 Peg b'"
    ) == [(1995, "Jupiter-like", False, True)]
    seven = ctx.rows(
        f"SELECT count(*), count(*) FILTER (is_temperate), max(planets_in_system) FROM {GOLD}.fct_exoplanet "
        "WHERE star = 'TRAPPIST-1'"
    )
    assert seven == [(7, 3, 7)]  # d, e and f; g gets a quarter of the light of Earth
    lines = list(csv.DictReader(TEXT.splitlines()))
    assert ctx.rows(f"SELECT count(*), count(radius_earths) FROM {GOLD}.fct_exoplanet") == [
        (len(lines), sum(bool(x["pl_rade"]) for x in lines))
    ]
    # the classes have no gap: every planet with a radius has one, and the others none
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_exoplanet WHERE (radius_earths IS NULL) <> (size_class IS NULL)"
    ) == [(0,)]
    assert f"{len(lines)} planets" in out.message


def test_the_years_and_the_finders(ctx):
    load(ctx)
    lines = list(csv.DictReader(TEXT.splitlines()))
    years = ctx.rows(
        "SELECT discovery_year, planets, planets_so_far, by_transit + by_radial_velocity + by_other_methods "
        f"FROM {GOLD}.fct_exoplanets_year ORDER BY 1"
    )
    assert [y[1] for y in years] == [y[3] for y in years], "the methods add up to the planets"
    assert years[-1][2] == len(lines) == sum(y[1] for y in years)
    for year, planets, so_far, _ in years:
        assert planets == sum(int(x["disc_year"]) == year for x in lines)
        assert so_far == sum(int(x["disc_year"]) <= year for x in lines)
    finders = ctx.rows(f"SELECT found_by, planets, share_pct, finder_rank FROM {GOLD}.fct_exoplanet_finder ORDER BY 4")
    assert finders[0][0] == "Kepler" and [f[3] for f in finders] == list(range(1, len(finders) + 1))
    assert finders[0][1] == sum(x["disc_facility"] == "Kepler" for x in lines)
    assert sum(f[1] for f in finders) == len(lines) and abs(sum(f[2] for f in finders) - 100) < 0.5
    assert ctx.rows(
        f"SELECT main_method, first_year FROM {GOLD}.fct_exoplanet_finder WHERE found_by = 'Arecibo Observatory'"
    ) == [("Pulsar Timing", 1992)]


def test_an_answer_that_cannot_be_right_stops_the_run(ctx):
    first, *rest = TEXT.splitlines()
    with pytest.raises(SourceError, match="form"):
        load(ctx, "\n".join([first + ",pl_moons", *rest]))
    with pytest.raises(SourceError, match="form"):
        load(ctx, '<?xml version="1.0"?><VOTABLE><INFO name="QUERY_STATUS" value="ERROR"/></VOTABLE>')
    with pytest.raises(DataQualityError, match="twice"):
        load(ctx, "\n".join([first, *rest, rest[0]]))
    with pytest.raises(DataQualityError, match="after 2027"):
        load(ctx, TEXT.replace(",2016,", ",2028,", 1))
    with pytest.raises(DataQualityError, match="delivers 5 planets"):
        load(ctx, "\n".join([first, *rest[:5]]))


def test_planets_that_went_missing_do_not_replace_the_ones_here(ctx):
    load(ctx)
    lines = TEXT.splitlines()
    with pytest.raises(DataQualityError, match="are here"):
        load(ctx, "\n".join(lines[:60]))
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_exoplanet") == [(len(lines) - 1,)]
    load(ctx, "\n".join(lines[:-2]))  # two were withdrawn
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_exoplanet") == [(len(lines) - 3,)]


def test_a_new_kind_of_mass_is_a_warning(ctx):
    load(ctx, TEXT.replace('"Msini"', '"Guess"', 1))
    assert not ctx.warnings[f"{mod.BRONZE}: the kinds of mass are known"] and all(ctx.checks.values())
