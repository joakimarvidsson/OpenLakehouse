"""The pipeline of large economies on real answers of the OECD that were recorded once (free to use, with credit)."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_economies import pipeline as mod
from openlakehouse_economies import source
from openlakehouse_economies.transforms import OUTLOOK_SQL
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/oecd_economies.zip"
GOLD = "lakehouse.gld_economies"
OCTOBER = "DATE '2026-10-31'"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "economies_medallion"

    def __init__(self, catalog):
        self.catalog, self.params, self.run_id = catalog, {"start_year": 2000}, f"r{id(self)}"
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
        known = {name: z.read(f"{name}.csv").decode() for name in source.QUESTIONS}
    asked = {f"/data/{table}/{key}": name for name, (table, key) in source.QUESTIONS.items()}

    def answer(request):
        assert request.url.params["startPeriod"] == "2000" and "labels=both" in request.headers["accept"]
        return httpx.Response(200, text=known[asked[request.url.path]])

    monkeypatch.setattr(get_settings(), "economies_url", "https://oecd.test")
    monkeypatch.setattr(
        source, "client", lambda headers: httpx.Client(transport=httpx.MockTransport(answer), headers=headers)
    )
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go():
        ctx = Ctx(cat)
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    go.known = known
    return go


def delivered(text, area, measure, period, unit=""):
    """The numbers of the OECD, read without the code under test."""
    rows = csv.DictReader(io.StringIO(text))
    return [
        float(r["OBS_VALUE"])
        for r in rows
        if r["REF_AREA: Reference area"].startswith(area + ":")
        and r["MEASURE: Measure"].startswith(measure + ":")
        and r.get("UNIT_MEASURE: Unit of measure", "").startswith(unit)
        and r["TIME_PERIOD: Time period"] == period
    ]


def test_months_have_the_numbers_of_the_oecd(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    ((jobless, long_rate, exports, balance, imports),) = ctx.rows(
        "SELECT unemployment_pct, long_rate_pct, exports_usd, trade_balance_usd, imports_usd "
        f"FROM {GOLD}.fct_economy_month WHERE economy_code = 'DEU' AND month_end = {OCTOBER}"
    )
    month = run.known["month"]
    assert [jobless] == delivered(month, "DEU", "UNEMP", "2026-10")
    assert [long_rate] == delivered(month, "DEU", "IRLT", "2026-10")
    assert exports == pytest.approx(delivered(month, "DEU", "EX", "2026-10", "USD:")[0] * 1e9)
    assert balance == pytest.approx(exports - imports) and 100e9 < exports < 200e9


def test_inflation_comes_from_the_newer_table_first(run):
    """Germany is only in the older table of prices, Japan's numbers go on only in the newer one."""
    ctx = run()
    found = dict(
        ctx.rows(f"SELECT economy_code, inflation_pct FROM {GOLD}.fct_economy_month WHERE month_end = {OCTOBER}")
    )
    old, new = run.known["prices_before"], run.known["prices"]
    assert not delivered(new, "DEU", "CPI", "2026-10") and found["DEU"] in delivered(old, "DEU", "CPI", "2026-10")
    assert not delivered(old, "JPN", "CPI", "2026-10") and found["JPN"] in delivered(new, "JPN", "CPI", "2026-10")
    # The newer table says EA for the euro area, the older one EA20. There is one row, from the newer one.
    assert found["EURO"] in delivered(new, "EA", "CPI", "2026-10")
    # The USA did not count prices in October 2025, so nothing can be compared with that month.
    assert found["USA"] is None


def test_economies_are_countries_and_groups(run):
    ctx = run()
    kinds = dict(ctx.rows(f"SELECT kind, count(*) FROM {GOLD}.dim_economy GROUP BY 1"))
    assert kinds == {"country": 51, "group": 6}
    names = dict(ctx.rows(f"SELECT economy_code, economy FROM {GOLD}.dim_economy"))
    assert (names["CHN"], names["KOR"], names["EURO"]) == ("China", "South Korea", "Euro area")
    for table in ("fct_economy_month", "fct_economy_quarter", "fct_outlook_year", "fct_newest"):
        assert not ctx.rows(
            f"SELECT economy_code FROM {GOLD}.{table} WHERE economy_code NOT IN "
            f"(SELECT economy_code FROM {GOLD}.dim_economy)"
        )


def test_forecasts_and_what_is_known(run):
    ctx = run()
    ((growth, inflation, debt, edition),) = ctx.rows(
        "SELECT gdp_growth_pct, inflation_pct, public_debt_pct_gdp, edition "
        f"FROM {GOLD}.fct_outlook_year WHERE economy_code = 'USA' AND year = 2027"
    )
    outlook = run.known["outlook"]
    assert [growth] == delivered(outlook, "USA", "GDPV_ANNPCT", "2027")
    assert [inflation] == delivered(outlook, "USA", "CPI_YTYPCT", "2027")
    assert [debt] == delivered(outlook, "USA", "GGFLQ", "2027") and "DF_EO(" in edition
    ((last,),) = ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_outlook_year WHERE is_forecast")
    assert last == 2028


@pytest.mark.parametrize(("today", "first"), [("2027-04-30", 2026), ("2027-05-01", 2027)])
def test_a_year_is_a_forecast_until_it_was_counted(today, first):
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE v AS SELECT 'outlook' AS dataset, 'USA' AS economy_code, 'GDPV_ANNPCT' AS series, "
        "make_date(y::INT, 12, 31) AS period_end, 1.0 AS value FROM range(2024, 2029) t(y)"
    )
    rows = con.sql(OUTLOOK_SQL, params={"today": dt.date.fromisoformat(today)}).to_arrow_table().to_pylist()
    assert min(r["year"] for r in rows if r["is_forecast"]) == first


def test_the_newest_number_of_each_country(run):
    ctx = run()
    rows = ctx.rows(
        f"SELECT economy_code, value, period_end FROM {GOLD}.fct_newest WHERE indicator = 'Unemployment rate' "
        "AND economy_code IN ('USA', 'JPN') ORDER BY 1"
    )
    assert [(c, d) for c, _, d in rows] == [("JPN", dt.date(2026, 10, 31)), ("USA", dt.date(2026, 11, 30))]
    ((oldest,),) = ctx.rows(f"SELECT min(period_end) FROM {GOLD}.fct_newest")
    assert oldest > dt.date(2025, 11, 30)


def test_loading_again_changes_nothing(run):
    q = f"SELECT count(*), sum(exports_usd::DECIMAL(38, 2)) FROM {GOLD}.fct_economy_month"
    assert run().rows(q) == run().rows(q)


def test_a_missing_part_stops_the_run(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_economy_month")
    month = run.known["month"]
    run.known["month"] = "\n".join(line for line in month.split("\n") if "UNEMP:" not in line)
    with pytest.raises(DataQualityError, match=r"no longer delivers UNEMP\.PT_LF"):
        run()
    run.known["month"] = "\n".join(month.split("\n")[:50])
    with pytest.raises(DataQualityError, match="countries by month"):
        run()
    run.known["month"] = "a,b\n1,2\n"
    with pytest.raises(source.SourceError, match="does not know"):
        run()
    assert before[0][0] > 1000


def test_years_that_make_no_sense_are_refused():
    mod.check({"start_year": 1960})
    for year in (1959, dt.datetime.now(dt.UTC).year):
        with pytest.raises(ValueError, match="start_year"):
            mod.check({"start_year": year})
