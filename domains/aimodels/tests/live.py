"""The AI models pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/aimodels/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_aimodels import pipeline as mod
from test_aimodels import GOLD, Ctx, catalog


def test_models_and_data_centers_of_today(tmp_path):
    ctx = Ctx(catalog(tmp_path))
    for step in mod.pipeline.steps:
        print(step.fn(ctx).message)
    assert all(ctx.checks.values()), ctx.checks
    ((models, measured, makers),) = ctx.rows(
        f"SELECT count(*), count(capability_index), count(DISTINCT country_code) FROM {GOLD}.dim_model"
    )
    assert models > 3500 and measured > 250 and makers > 25
    ((sites, power),) = ctx.rows(f"SELECT count(*), sum(power_mw) FROM {GOLD}.dim_data_center")
    assert sites > 80 and 10_000 < power < 200_000
