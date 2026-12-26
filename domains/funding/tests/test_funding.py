"""The pipeline of hedge funds and funding markets on real series of the OFR that were recorded once (no copyright)."""

from __future__ import annotations

import datetime as dt
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_funding import pipeline as mod
from openlakehouse_funding import source
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/ofr_funding.zip"
GOLD = "lakehouse.gld_funding"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "funding_medallion"

    def __init__(self, catalog):
        self.catalog, self.params, self.run_id = catalog, {}, f"r{id(self)}"
        self.checks = {}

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
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch):
    with zipfile.ZipFile(FIXTURE) as z:
        known = {name: json.loads(z.read(f"{name}.json")) for name in source.DATASETS}

    def answer(request):
        name = request.url.params["dataset"]
        assert request.url.path == f"/{source.DATASETS[name]}/series/dataset"
        return httpx.Response(200, json=known[name])

    monkeypatch.setattr(get_settings(), "funding_url", "https://ofr.test")
    monkeypatch.setattr(source, "client", lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go():
        ctx = Ctx(cat)
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    go.known = {n: a["timeseries"] for n, a in known.items()}
    return go


def values(series):
    return series["timeseries"]["aggregation"]


def test_hedge_funds_by_strategy(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    ((funds, net, leverage, change),) = ctx.rows(
        "SELECT funds, net_assets_usd / 1e9, leverage, net_assets_change_1y_pct "
        f"FROM {GOLD}.fct_strategy_quarter WHERE strategy_key = 'all' AND quarter_end = DATE '2026-09-30'"
    )
    assert (funds, net) == (2347, 5573) and leverage == pytest.approx(13869 / 5573) and 15 < change < 20
    # The leverage that the OFR names for a strategy is the same as assets for each dollar of the investors.
    ((relative,),) = ctx.rows(
        f"SELECT leverage FROM {GOLD}.fct_strategy_quarter JOIN {GOLD}.dim_strategy USING (strategy_key) "
        "WHERE strategy = 'Relative value' AND quarter_end = DATE '2026-09-30'"
    )
    named = dict(values(run.known["fpf"]["FPF-STRATEGY_RV_LEVERAGERATIO_NAVWMEAN"]))["2026-09-30"]
    assert relative == pytest.approx(named, rel=0.01)
    ((lenders, all_of_them),) = ctx.rows(
        f"SELECT (SELECT sum(borrowing_usd) FROM {GOLD}.fct_lender_quarter WHERE quarter_end = DATE '2026-09-30'), "
        f"(SELECT borrowing_usd FROM {GOLD}.fct_strategy_quarter WHERE strategy_key = 'all' "
        "AND quarter_end = DATE '2026-09-30')"
    )
    assert lenders == all_of_them == 7768e9


def test_what_they_bet_on(run):
    ctx = run()
    ((shares, net),) = ctx.rows(
        f"SELECT sum(share_pct), sum(net_usd) FILTER (asset_class = 'US government debt') / 1e9 "
        f"FROM {GOLD}.fct_exposure_quarter WHERE quarter_end = DATE '2026-09-30'"
    )
    assert shares == pytest.approx(100) and net == pytest.approx(2428 - 1508)
    assert ctx.rows(
        f"SELECT middle_fund_pct, worst_20th_pct FROM {GOLD}.fct_stress_quarter "
        "WHERE scenario = 'Shares fall 20%' AND quarter_end = DATE '2026-09-30'"
    ) == [(-7.0, -22.7)]
    ((investors,),) = ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_investor_quarter WHERE quarter_end = DATE '2026-09-30'"
    )
    assert investors == 8


def test_final_repo_numbers_replace_preliminary_ones(run):
    day = "2026-06-30"
    final = next(x for x in values(run.known["repo"]["REPO-GCF_AR_TOT-F"]) if x[0] == day)
    final[1] = 9.99
    ctx = run()
    rows = ctx.rows(
        f"SELECT day, rate_pct, is_final FROM {GOLD}.fct_repo_day WHERE market_key = 'gcf' AND kind = 'total' "
        f"AND day IN (DATE '{day}', DATE '2026-12-23') ORDER BY day"
    )
    assert rows == [(dt.date(2026, 6, 30), 9.99, True), (dt.date(2026, 12, 23), 4.22, False)]


def test_terms_of_repo_have_one_name_before_and_after_the_change(run):
    """In August 2025 the OFR split "up to 30 days" into 2 to 7 days and 8 to 30 days."""
    ctx = run()
    rows = ctx.rows(
        f"SELECT day, rate_pct, volume_usd FROM {GOLD}.fct_repo_day WHERE market_key = 'triparty' "
        "AND part = '2 to 30 days' AND day IN (DATE '2025-08-12', DATE '2026-12-22') ORDER BY day"
    )
    assert [round(v / 1e9, 1) for *_, v in rows] == [180.7, 172.2]
    repo = run.known["repo"]
    pairs = [
        (
            dict(values(repo[f"REPO-TRIV1_AR_{c}-P"]))["2026-12-22"],
            dict(values(repo[f"REPO-TRIV1_TV_{c}-P"]))["2026-12-22"],
        )
        for c in ("B27", "B830")
    ]
    assert rows[1][1] == pytest.approx(sum(r * v for r, v in pairs) / sum(v for _, v in pairs))


def test_money_market_funds(run):
    ctx = run()
    ((total, share),) = ctx.rows(
        "SELECT sum(amount_usd), max(share_pct) FILTER (asset = 'US Treasuries') "
        f"FROM {GOLD}.fct_money_fund_month WHERE month_end = DATE '2026-11-30'"
    )
    assert total == pytest.approx(values(run.known["mmf"]["MMF-MMF_TOT-M"])[-1][1]) and 43 < share < 44


def test_loading_again_changes_nothing(run):
    q = f"SELECT count(*), sum(volume_usd::DECIMAL(38, 2)) FROM {GOLD}.fct_repo_day"
    assert run().rows(q) == run().rows(q)


def test_numbers_that_do_not_add_up_stop_the_run(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_strategy_quarter")
    values(run.known["fpf"]["FPF-STRATEGY_MACRO_NAV_SUM"])[-1][1] *= 2
    with pytest.raises(DataQualityError, match="do not add up"):
        run()
    del run.known["fpf"]["FPF-ALLQHF_NAV_SUM"]
    with pytest.raises(DataQualityError, match="do not add up"):
        run()
    values(run.known["mmf"]["MMF-MMF_TOT-M"]).clear()
    assert before[0][0] == 550


def test_other_formats_are_refused():
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"series": []})))
    with pytest.raises(source.SourceError, match="does not know"):
        source.dataset(http, "https://ofr.test", "repo")
