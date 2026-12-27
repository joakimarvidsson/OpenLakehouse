"""Company profiles (ADR-0198) on the recorded figures of 13 companies (``test_filings``), and on what the pipelines of
trading and insiders made of their recorded files, in ``market_gold.json``."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest
from openlakehouse.lakehouse.tables import conform
from openlakehouse.pipelines.profiles import similar
from openlakehouse_filings import insiders, trading
from openlakehouse_filings import profiles as mod
from openlakehouse_filings.profile_figures import COMPANIES, FIGURES, NEEDED
from pyiceberg.catalog.sql import SqlCatalog
from test_filings import APPLE, Ctx, run  # noqa: F401  (run is a fixture)

GOLD, NVIDIA, JPMORGAN = "lakehouse.gld_companies", "0001045810", "0000019617"
MARKET = json.loads(Path(__file__).with_name("market_gold.json").read_text())
FILINGS = (NEEDED, COMPANIES, *(f"gld_filings.{t}" for t in ("fct_company_event", "dim_event")))
SCHEMAS = {
    "gld_trading.dim_security": trading.SECURITY_SCHEMA,
    "gld_trading.fct_security_month": trading.MONTH_SCHEMA,
    "gld_insiders.fct_company_month": insiders.COMPANY_MONTH_SCHEMA,
}


LOADED: dict[str, pa.Table] = {}  # Gold of the filings pipeline, which is run once


@pytest.fixture
def catalog(request, tmp_path):
    if not LOADED:
        run = request.getfixturevalue("run")
        run()
        for name in FILINGS:
            LOADED[name] = run.catalog.load_table(name).scan().to_arrow()
    found = SqlCatalog("p", uri=f"sqlite:///{tmp_path}/p.db", warehouse=f"file://{tmp_path}/profiles")
    found.create_namespace("gld_filings")
    for name, rows in LOADED.items():
        found.create_table(name, rows.schema).append(rows)
    return found


@pytest.fixture
def build(catalog):
    def go(market=MARKET) -> Ctx:
        for name, rows in market.items():
            catalog.create_namespace_if_not_exists(name.split(".")[0])
            table = catalog.create_table_if_not_exists(name, SCHEMAS[name])
            days = {k: [dt.date.fromisoformat(r[k]) for r in rows] for k in ("month_end", "first_day") if k in rows[0]}
            columns = {k: [r[k] for r in rows] for k in rows[0]} | days
            if "last_day" in columns:
                columns["last_day"] = [dt.date.fromisoformat(d) for d in columns["last_day"]]
            table.overwrite(conform(pa.table(columns), table))
        ctx = Ctx(catalog, {})
        ctx.said = []
        ctx.log = lambda message, level="INFO": ctx.said.append(message)
        ctx.out = mod.build(ctx)
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    return go


def value(ctx: Ctx, company: str, figure: str) -> float | None:
    ((found,),) = ctx.rows(f"SELECT {figure} FROM {GOLD}.fct_company_profile WHERE company_id = '{company}'")
    return found


def test_a_profile_has_the_figures_of_the_newest_year(build):
    ctx = build()
    # As Apple reported for 2025, in millions: revenue, profit, equity, assets, research, dividends and buybacks.
    ((revenue, net, equity, assets, research, paid, free),) = ctx.rows(
        "SELECT revenue, net_income, equity, assets, research_and_development, dividends_paid + share_buybacks, "
        f"free_cash_flow FROM lakehouse.{NEEDED} WHERE company_id = '{APPLE}' AND calendar_year = 2025"
    )
    assert (revenue, net) == (416_161e6, 112_010e6)
    assert value(ctx, APPLE, "revenue_usd") == revenue
    for figure, expected in (
        ("net_margin_pct", net / revenue),
        ("revenue_growth_pct", 416_161 / 391_035 - 1),
        ("return_on_equity_pct", net / equity),
        ("equity_pct", equity / assets),
        ("research_pct", research / revenue),
        ("paid_to_owners_pct", paid / revenue),
        ("free_cash_flow_pct", free / revenue),
    ):
        assert value(ctx, APPLE, figure) == pytest.approx(100 * expected), figure
    # A bank does not report these.
    assert value(ctx, JPMORGAN, "free_cash_flow_pct") is None and value(ctx, JPMORGAN, "net_margin_pct") > 20
    assert ctx.rows(f"SELECT DISTINCT year FROM {GOLD}.dim_figure WHERE topic = 'size'") == [(2025,)]


def test_owners_are_paid_with_dividends_or_by_buying_shares(build):
    ctx = build()
    rows = ctx.rows(
        "SELECT paid_to_owners_pct, 100 * dividends_paid / revenue FROM lakehouse.gld_filings.fct_company_year "
        f"JOIN {GOLD}.fct_company_profile USING (company_id) "
        "WHERE calendar_year = 2025 AND share_buybacks IS NULL AND dividends_paid IS NOT NULL"
    )
    assert rows and all(paid == pytest.approx(dividends) for paid, dividends in rows)


def test_insiders_and_bad_news_of_twelve_months(build):
    ctx = build()
    sold = sum(
        r["net_usd"]
        for r in MARKET["gld_insiders.fct_company_month"]
        if r["company_id"] == NVIDIA and r["who"] == "Directors and officers"
    )
    assert sold < 0 and value(ctx, NVIDIA, "insiders_net_usd") == pytest.approx(sold)
    # Filings of JPMorgan are loaded since January 2026 only, so nothing can be said about a year.
    assert value(ctx, JPMORGAN, "bad_news_1y") is None and value(ctx, APPLE, "bad_news_1y") == 0
    ((reports,),) = ctx.rows(
        "SELECT count(DISTINCT company_id || accession) FROM lakehouse.gld_filings.fct_company_event "
        "JOIN lakehouse.gld_filings.dim_event USING (item_code) WHERE is_warning AND NOT is_correction "
        f"AND company_id <> '{JPMORGAN}' "
        "AND filed_on > (SELECT max(filed_on) FROM lakehouse.gld_filings.fct_company_event) - INTERVAL 12 MONTH"
    )
    assert ctx.rows(f"SELECT sum(bad_news_1y) FROM {GOLD}.fct_company_profile") == [(reports,)]


def test_trading_is_of_the_share_that_is_traded_most(build):
    # The recorded files have half a year only, so the change of a year is set by hand, for a second share of Apple too.
    months = [dict(r) for r in MARKET["gld_trading.fct_security_month"]]
    for r in months:
        r["change_1y_pct"] = 25.0 if r["ticker"] == "AAPL" else None
    second = [r | {"ticker": "AAPL.B", "shares_traded": 1.0, "change_1y_pct": 900.0} for r in months]
    second = [r for r, first in zip(second, months, strict=True) if first["ticker"] == "AAPL"]
    shares = MARKET["gld_trading.dim_security"]
    shares = [*shares, *(r | {"ticker": "AAPL.B"} for r in shares if r["ticker"] == "AAPL")]
    ctx = build(MARKET | {"gld_trading.fct_security_month": [*months, *second], "gld_trading.dim_security": shares})
    assert value(ctx, APPLE, "trading_change_1y_pct") == 25


def test_ranks_among_all_and_in_the_industry(build):
    ctx = build()
    rows = ctx.rows(
        "SELECT value, value_1y_before, rank_of_all, companies, percentile, rank_in_industry, companies_in_industry "
        f"FROM {GOLD}.fct_company_figure WHERE figure = 'revenue_usd' ORDER BY value DESC"
    )
    assert [r[2] for r in rows] == list(range(1, 14)) and {r[3] for r in rows} == {13}
    assert rows[0][4] == 100 and rows[-1][4] == 0
    assert {r[5:] for r in rows} == {(1, 1)}  # Each recorded company is of another industry.
    assert ctx.rows(
        f"SELECT value_1y_before FROM {GOLD}.fct_company_figure WHERE figure = 'revenue_usd' AND company_id = '{APPLE}'"
    ) == [(391_035e6,)]


def test_companies_of_one_industry_are_ranked_together(build, catalog):
    table = catalog.load_table(COMPANIES)
    rows = table.scan().to_arrow()
    at = rows.schema.get_field_index("industry")
    table.overwrite(
        rows.set_column(
            at, rows.schema.field(at), pa.array(["Shops"] * 3 + [None] * (len(rows) - 3), rows.schema.field(at).type)
        )
    )
    ranked = build().rows(
        "SELECT industry, rank_in_industry, companies_in_industry, rank_of_all "
        f"FROM {GOLD}.fct_company_figure WHERE figure = 'assets_usd' ORDER BY rank_of_all"
    )
    assert [r[1:3] for r in ranked if r[0]] == [(1, 3), (2, 3), (3, 3)]
    assert {r[1:3] for r in ranked if not r[0]} == {(None, None)}


def test_a_share_of_nearly_no_revenue_says_nothing(build, catalog):
    table = catalog.load_table(NEEDED)
    rows = table.scan().to_arrow().to_pylist()
    for r in rows:
        if r["company_id"] == APPLE:
            r["revenue"] = 900_000.0
    table.overwrite(pa.Table.from_pylist(rows, schema=table.scan().to_arrow().schema))
    ctx = build()
    assert value(ctx, APPLE, "revenue_usd") == 900_000 and value(ctx, APPLE, "net_margin_pct") is None
    assert value(ctx, APPLE, "revenue_growth_pct") is None and value(ctx, APPLE, "equity_pct") is not None


def test_values_that_cannot_be_are_left_out(build, catalog):
    """The SEC's real files have a loss of 3,500 billion dollars and equity of five times the assets."""
    table = catalog.load_table(NEEDED)
    known = table.scan().to_arrow()
    rows = known.to_pylist()
    for r in rows:
        if r["company_id"] == APPLE:
            r["net_income"], r["equity"] = -3.5e12, 5 * r["assets"]
        if r["company_id"] == NVIDIA:
            r["equity"] = 1000.0
    table.overwrite(pa.Table.from_pylist(rows, schema=known.schema))
    ctx = build()
    assert [value(ctx, APPLE, f) for f in ("net_margin_pct", "return_on_equity_pct", "equity_pct")] == [None] * 3
    assert value(ctx, APPLE, "operating_margin_pct") > 20 and value(ctx, NVIDIA, "return_on_equity_pct") is None


def test_a_company_that_reports_little_is_not_like_everybody():
    ranks = np.array([[50.0] * 8, [60.0] * 8, [50.0] * 5 + [np.nan] * 3])
    how = {"key": "a", "other": "b", "neighbours": 5, "in_common": 5}
    assert similar(["x", "y", "z"], ranks, **how).to_pylist()[0]["b"] == "z"
    found = similar(["x", "y", "z"], ranks, **how, share=0.75).to_pylist()
    assert [(r["a"], r["b"]) for r in found] == [("x", "y"), ("y", "x"), ("z", "x"), ("z", "y")]


def test_every_table_joins_the_companies_and_has_their_names(build):
    ctx = build()
    for fact, name, key in (
        ("fct_company_profile", "company", "company_id"),
        ("fct_company_figure", "company", "company_id"),
        ("fct_similar_company", "company", "company_id"),
        ("fct_similar_company", "similar_name", "similar_company"),
    ):
        same = f"{GOLD}.{fact} f JOIN lakehouse.{COMPANIES} d ON d.company_id = f.{key} AND d.name = f.{name}"
        assert ctx.rows(f"SELECT count(*) FROM {same}") == ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact}")
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_company_figure ANTI JOIN {GOLD}.dim_figure USING (figure)") == [
        (0,)
    ]
    ((companies, places, least),) = ctx.rows(
        f"SELECT count(DISTINCT company_id), max(place_in_list), min(figures) FROM {GOLD}.fct_similar_company"
    )
    assert companies == 13 and places == 10 and least >= mod.IN_COMMON


def test_a_pipeline_that_has_not_run_is_named_and_left_out(build):
    ctx = build({})
    assert ctx.out.message == f"13 companies with {len(FIGURES) - 2} figures, without " + (
        "insiders_medallion, trading_medallion"
    )
    assert "insiders_medallion, trading_medallion" in ctx.said[0]
    assert value(ctx, NVIDIA, "insiders_net_usd") is None and value(ctx, NVIDIA, "revenue_usd") > 1e11
    assert not [t for t in ctx.edges[0][0] if "trading" in t or "insiders" in t]
    assert value(build(), NVIDIA, "insiders_net_usd") < 0  # there once its pipeline has run


def test_without_companies_it_says_what_to_run(tmp_path):
    empty = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    with pytest.raises(ValueError, match="filings_medallion first"):
        mod.build(Ctx(empty, {}))
