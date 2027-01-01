"""The moves pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/moves/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_moves import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_moves import GOLD, Ctx


def test_the_newest_years_of_all_places(tmp_path):
    first = dt.date.today().year - 4
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), first_year=first)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    # Whether the newest years are out is up to the IRS (ADR-0260): on 1 January 2027 the incomes of 2024 were not.
    assert all(passed for check, passed in ctx.checks.items() if "are published" not in check), ctx.checks
    assert sum("are published" in check for check in ctx.checks) == 2
    ((states, balance, came),) = ctx.rows(
        f"SELECT count(*), sum(net_people), sum(came_people) FROM {GOLD}.fct_state_year WHERE year = {first}"
    )
    assert states == 51 and abs(balance) < 1_000 and 4_000_000 < came < 12_000_000
    ((pairs, counties),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT to_county) FROM {GOLD}.fct_county_move WHERE year = {first}"
    )
    assert pairs > 40_000 and counties > 2_500
    ((counties, income),) = ctx.rows(
        f"SELECT count(*), sum(income_usd) FROM {GOLD}.fct_county_income_year WHERE year = {first}"
    )
    assert counties > 3_100 and income > 14e12


def test_files_of_the_first_year_are_there(tmp_path):
    """Their names differ from those of later years."""
    from openlakehouse_moves import source

    with source.client() as http:
        incomes = source.load(http, mod.SOURCE, "incomes", source.FIRST_YEAR)
        groups = source.load(http, mod.SOURCE, "groups", source.FIRST_YEAR)
    assert incomes.rows.num_rows > 25_000 and groups.rows.num_rows == 51 * 8 * 5 * 4 * 7
