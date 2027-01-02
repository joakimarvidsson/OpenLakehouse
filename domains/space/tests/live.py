"""The space pipeline against the catalogue itself. Not collected by default, because it needs the internet:
``uv run pytest domains/space/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_space import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_space import GOLD, Ctx


def test_all_files(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    assert all(ctx.warnings.values()), ctx.warnings
    ((launches, sites),) = ctx.rows(f"SELECT count(*), count(DISTINCT launch_site) FROM {GOLD}.fct_launch")
    ((working, flying),) = ctx.rows(
        f"SELECT count(*) FILTER (is_active), count(*) FILTER (is_in_orbit) FROM {GOLD}.fct_object"
    )
    assert launches > 7400 and sites > 40 and working > 15_000 and flying > 30_000


def test_all_planets_of_other_stars(tmp_path):
    from openlakehouse_space import exoplanets

    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in exoplanets.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    assert all(ctx.warnings.values()), ctx.warnings
    ((planets, stars, sized, near),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT star), count(size_class), min(distance_light_years) FROM {GOLD}.fct_exoplanet"
    )
    assert planets > 6000 and stars > 4500 and sized > 0.98 * planets and 4.2 < near < 4.3
    assert ctx.rows(f"SELECT found_by FROM {GOLD}.fct_exoplanet_finder WHERE finder_rank = 1") == [("Kepler",)]
    ((first, total),) = ctx.rows(f"SELECT min(discovery_year), max(planets_so_far) FROM {GOLD}.fct_exoplanets_year")
    assert first < 1996 and total == planets
    near = ctx.rows(
        f"SELECT planet FROM {GOLD}.fct_exoplanet WHERE is_temperate AND radius_earths < 1.6 "
        "ORDER BY distance_light_years LIMIT 1"
    )
    assert near == [("Proxima Cen b",)]
