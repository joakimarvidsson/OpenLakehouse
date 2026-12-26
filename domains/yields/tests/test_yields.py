"""The yields pipeline on the Treasury's own files of 2024 to 2026 (work of the US government, free of copyright in the
United States). ``live.py`` asks the Treasury itself."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_yields import pipeline as mod
from openlakehouse_yields import source
from pyiceberg.catalog.sql import SqlCatalog

ZIPPED = zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/treasury_rates.zip")
FILES = {n.removesuffix(".csv"): ZIPPED.read(n).decode() for n in ZIPPED.namelist()}
NOMINAL, REAL = "daily_treasury_yield_curve", "daily_treasury_real_yield_curve"
FACTS = "SELECT * FROM lakehouse.gld_yields.fct_rate_day ORDER BY ALL"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "yields_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges = {}, []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    fetch = source.fetch
    monkeypatch.setattr(mod, "this_year", lambda: 2026)

    def go(files=FILES, from_year=2024):
        asked = []

        def answer(r: httpx.Request) -> httpx.Response:
            year = r.url.path.split("/")[-2]
            assert r.url.params["field_tdr_date_value"] == year
            asked.append(f"{r.url.params['type']}-{year}")
            text = files.get(asked[-1])
            return httpx.Response(404, text="<html>Page not found") if text is None else httpx.Response(200, text=text)

        monkeypatch.setattr(source, "fetch", lambda url, a, b: fetch(url, a, b, httpx.MockTransport(answer), 0))
        ctx = Ctx(cat, {"from_year": from_year})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        ctx.asked = asked
        return ctx

    go.catalog = cat
    return go


def edited(old: str, new: str, name: str = f"{NOMINAL}-2026") -> dict[str, str]:
    assert FILES[name].count(old) == 1
    return {**FILES, name: FILES[name].replace(old, new)}


def test_rates_become_facts_with_their_maturity(run):
    ctx = run()
    # Against the Treasury's own table: 10 years paid 5.04% on December 24, 2026, and 5.03% the day before.
    assert ctx.rows(
        "SELECT rate_pct, change_1d_bp, curve, months, maturity, kind FROM lakehouse.gld_yields.fct_rate_day "
        "JOIN lakehouse.gld_yields.dim_maturity USING (maturity_key) "
        "WHERE maturity_key = 'nominal_10y' AND rate_date = '2026-12-24'"
    ) == [(5.04, 1.0, "nominal", 120.0, "10 years", "Note")]
    assert ctx.rows(
        "SELECT maturity_key, maturity, kind FROM lakehouse.gld_yields.dim_maturity "
        "WHERE maturity_key IN ('nominal_1.5m', 'nominal_1y', 'nominal_30y', 'real_5y') ORDER BY curve, months"
    ) == [
        ("nominal_1.5m", "1.5 months", "Bill"),
        ("nominal_1y", "1 year", "Bill"),
        ("nominal_30y", "30 years", "Bond"),
        ("real_5y", "5 years", "Inflation-protected"),
    ]
    facts, joined = ctx.rows(
        "SELECT count(*) FROM lakehouse.gld_yields.fct_rate_day UNION ALL SELECT count(*) FROM "
        "lakehouse.gld_yields.fct_rate_day JOIN lakehouse.gld_yields.dim_maturity USING (maturity_key)"
    )
    assert facts == joined and facts[0] > 13_000 and all(ctx.checks.values()), ctx.checks
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_yields.rejects") == [(0,)]  # an empty cell is no mistake


def test_the_curve_has_spreads_and_expected_inflation(run):
    ctx = run()
    assert ctx.rows(
        "SELECT rate_3m, rate_2y, rate_10y, spread_10y_2y_bp, spread_10y_3m_bp, is_inverted, expected_inflation_5y, "
        "expected_inflation_10y FROM lakehouse.gld_yields.fct_curve_day WHERE rate_date = '2026-12-24'"
    ) == [(4.46, 4.85, 5.04, 19.0, 58.0, False, 2.16, 2.17)]
    # Two years paid more than ten until September 2024.
    assert ctx.rows(
        "SELECT max(rate_date) FROM lakehouse.gld_yields.fct_curve_day WHERE is_inverted AND rate_date < '2025-01-01'"
    ) == [(dt.date(2024, 9, 5),)]


def test_changes_do_not_reach_over_gaps(run):
    """The 1.5 month bill began on February 18, 2025, so it has no change in a year before February 2026."""
    assert run().rows(
        "SELECT min(rate_date) FILTER (change_1d_bp IS NOT NULL), min(rate_date) FILTER (change_1y_bp IS NOT NULL) "
        "FROM lakehouse.gld_yields.fct_rate_day WHERE maturity_key = 'nominal_1.5m'"
    ) == [(dt.date(2025, 2, 19), dt.date(2026, 2, 18))]


def test_later_runs_ask_for_two_years_and_corrections_count(run, monkeypatch):
    first = run()
    ctx = run(edited("\n12/24/2026,4.35,", "\n12/24/2026,4.30,"), from_year=None)
    assert ctx.asked == [f"{k}-{y}" for k in (NOMINAL, REAL) for y in (2025, 2026)]
    q = (
        "SELECT rate_pct FROM lakehouse.gld_yields.fct_rate_day "
        "WHERE maturity_key = 'nominal_1m' AND rate_date = '2026-12-24'"
    )
    assert ctx.rows(q) == [(4.30,)] and len(ctx.rows(FACTS)) == len(first.rows(FACTS))


def test_the_same_rates_again_change_nothing(run):
    assert run().rows(FACTS) == run().rows(FACTS)


@pytest.mark.parametrize(
    "old, new, reason",
    [
        ("\n12/24/2026,4.35,", "\n12/24/2026,n/a,", "not a number"),
        ("\n12/24/2026,4.35,", "\n12/24/2026,435,", "impossible rate"),
    ],
)
def test_bad_rates_are_set_aside(run, old, new, reason):
    ctx = run(edited(old, new))
    assert ctx.rows("SELECT curve, rate_date, maturity, reason FROM lakehouse.slv_yields.rejects") == [
        ("nominal", "12/24/2026", "1 Mo", reason)
    ]


def test_a_day_that_cannot_be_read_is_set_aside(run):
    ctx = run(edited("\n12/24/2026,", "\n2026-12-24,"))
    assert ctx.rows("SELECT DISTINCT reason FROM lakehouse.slv_yields.rejects") == [("unreadable date",)]


def test_a_new_maturity_needs_no_change(run):
    ctx = run(edited('"30 Yr"', '"40 Yr"'))
    assert ctx.rows(
        "SELECT maturity, kind FROM lakehouse.gld_yields.dim_maturity WHERE maturity_key='nominal_40y'"
    ) == [("40 years", "Bond")]


def test_a_year_that_has_not_begun_is_no_mistake_but_a_past_one_is(run):
    ctx = run({n: t for n, t in FILES.items() if "2026" not in n})
    assert ctx.rows("SELECT max(rate_date) FROM lakehouse.gld_yields.fct_curve_day") == [(dt.date(2025, 12, 31),)]
    before = ctx.rows(FACTS)
    with pytest.raises(DataQualityError, match="no rates for real 2025"):
        run({n: t for n, t in FILES.items() if n != f"{REAL}-2025"})
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(FACTS)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run({n: t.replace("/20", "-20") for n, t in FILES.items()})
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_an_unknown_format_is_an_error():
    for text in ("<html>maintenance</html>", "Date\n12/24/2026\n", "Day,1 Mo\n"):
        with pytest.raises(source.SourceError, match="is not its table of daily rates"):
            source.parse(text, "nominal")


def test_parameters():
    assert mod.pipeline.resolve_params({}) == {"from_year": None}
    for bad in (1989, 2999):
        with pytest.raises(ValueError, match="from_year must be"):
            mod.pipeline.resolve_params({"from_year": bad})
