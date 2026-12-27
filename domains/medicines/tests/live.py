"""The medicines pipeline against the source itself. Not collected by default, because it needs the internet:
``uv run pytest domains/medicines/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_medicines import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_medicines import GOLD, Ctx


def test_all_years(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((first, medicines, current),) = ctx.rows(
        f"SELECT min(first_month)::VARCHAR, count(*), count(*) FILTER (is_current) FROM {GOLD}.dim_medicine"
    )
    assert first == "2013-11-01" and medicines > 10_000 and current > 5_000
    # In June 2020 the list had Lipitor of 20 mg at more than 100 times the price of its generic.
    ((price, generic),) = ctx.rows(
        f"SELECT price_usd, generic_price_usd FROM {GOLD}.fct_medicine_month "
        "WHERE medicine = 'LIPITOR 20 MG TABLET' AND month = DATE '2020-06-01'"
    )
    assert price > 100 * generic > 0
