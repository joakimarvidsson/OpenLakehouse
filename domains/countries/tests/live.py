"""The countries pipeline against the World Bank itself. Not collected by default, because it needs the internet:
``uv run pytest domains/countries/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

from openlakehouse_countries import pipeline as mod
from openlakehouse_countries import source
from openlakehouse_countries.indicators import INDICATORS
from pyiceberg.catalog.sql import SqlCatalog
from test_countries import Ctx


def test_the_newest_edition_from_the_world_bank(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((countries, world),) = ctx.rows(
        "SELECT count(DISTINCT country_code) FILTER (NOT is_group), "
        "max(population) FILTER (country_code = 'WLD') / 1e9 "
        "FROM lakehouse.gld_countries.fct_country_year JOIN lakehouse.gld_countries.dim_country USING (country_code)"
    )
    assert countries > 210 and 8 < world < 10


def test_every_figure_may_be_passed_on():
    """Some figures of the World Bank belong to others, such as military spending. Those have no place here."""
    codes = ";".join(i.code for i in INDICATORS)
    with source.client() as http:
        url = f"https://api.worldbank.org/v2/sources/2/series/{codes}/metadata"
        answer = source.ask(http, url, source.WHAT, params={"format": "json", "per_page": "5000"}).json()
    figures = answer["source"][0]["concept"][0]["variable"]
    licences = {f["id"]: {m["value"] for m in f["metatype"] if m["id"] == "License_Type"} for f in figures}
    assert licences == {i.code: {"CC BY-4.0"} for i in INDICATORS}
