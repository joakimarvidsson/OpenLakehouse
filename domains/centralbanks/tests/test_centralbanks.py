"""The central banks pipeline on rows recorded from the BIS: twelve countries since 2015, and their house prices since
2004, values unchanged. ``live.py``
asks the BIS itself."""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_centralbanks import pipeline as mod
from openlakehouse_centralbanks import source
from openlakehouse_centralbanks.countries import EURO_SINCE, ISO3
from pyiceberg.catalog.sql import SqlCatalog


def unpacked(body: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        return z.read(z.namelist()[0]).decode()


def packed(text: str, name: str = "file.csv") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        z.writestr(name, text)
    return out.getvalue()


with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/bis_statistics.zip") as z:
    FILES = {k: z.read(name) for k, name in source.FILES.items()}
GOLD = "lakehouse.gld_central_banks"
MONTHS = f"SELECT * FROM {GOLD}.fct_country_month ORDER BY ALL"
BUILT = f"SELECT count(*), sum(policy_rate_pct), sum(inflation_pct) FROM {GOLD}.fct_country_month"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "central_banks_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges, self.logs = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        self.logs.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(files=FILES):
        names = {name: k for k, name in source.FILES.items()}

        def answer(r: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=files[names[r.url.path.rsplit("/", 1)[1]]])

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def edited(name: str, change) -> dict[str, bytes]:
    """The files with some lines of one changed, as in another edition. ``change`` gets a line and returns one."""
    lines = unpacked(FILES[name]).splitlines(keepends=True)
    out = [change(line) for line in lines]
    assert out != lines
    return {**FILES, name: packed("".join(out))}


def swedish(old: str, new: str):
    """Change the day 2026-12-14 of Sweden."""
    return edited("policy_rates", lambda x: x.replace(old, new, 1) if ",SE: Sweden,2026-12-14," in x else x)


def test_figures_are_those_of_the_bis(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows(
        f"SELECT changed_on, previous_rate_pct, rate_pct, change_points, direction FROM {GOLD}.fct_rate_change "
        "WHERE country_code = 'USA' ORDER BY 1 DESC LIMIT 1"
    ) == [(dt.date(2026, 12, 10), 3.875, 4.125, 0.25, "raise")]
    ((day, old, new, points, direction, days),) = ctx.rows(
        f"SELECT * EXCLUDE (country_code) FROM {GOLD}.fct_rate_change WHERE country_code = 'SWE' "
        "ORDER BY changed_on DESC LIMIT 1"
    )
    assert (day, old, new, points, direction) == (dt.date(2026, 11, 11), 2.0, 1.75, 0.25, "raise") and days > 100
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_central_banks.rejects") == [(0,)]


def test_the_rate_of_a_month_is_the_one_that_the_bis_gives(run):
    """The BIS also delivers a rate for each month. We take the last day instead, which the newest month has too."""
    ctx = run()
    assert ctx.rows(
        "SELECT count(*), max(abs(m.policy_rate_pct - o.value)) FROM lakehouse.slv_central_banks.observations o "
        f"JOIN {GOLD}.fct_country_month m ON m.country_code = o.country_code AND m.month = o.period_start "
        "WHERE o.item = 'policy_rate_month'"
    ) == ctx.rows("SELECT count(*), 0.0 FROM lakehouse.slv_central_banks.observations WHERE item = 'policy_rate_month'")
    ((n, real),) = ctx.rows(
        f"SELECT count(*), max(abs(policy_rate_pct - inflation_pct - real_rate_pct)) FROM {GOLD}.fct_country_month"
    )
    assert n > 1500 and real < 0.001
    ((month, rate, inflation),) = ctx.rows(
        f"SELECT month, policy_rate_pct, inflation_pct FROM {GOLD}.fct_country_month WHERE country_code = 'SWE' "
        "ORDER BY month DESC LIMIT 1"
    )
    assert (month, rate, inflation) == (dt.date(2026, 12, 1), 2.0, None)  # inflation comes later


def test_countries_with_the_euro_have_its_rate(run):
    ctx = run()
    rates = {
        (c, m): (rate, euro)
        for c, m, rate, euro in ctx.rows(
            f"SELECT country_code, month, policy_rate_pct, is_euro_rate FROM {GOLD}.fct_country_month"
        )
    }
    for month in {m for _, m in rates}:
        assert rates[("DEU", month)] == rates[("ESP", month)] == (rates[("EMU", month)][0], True)
    assert rates[("EMU", dt.date(2024, 1, 1))][1] is False
    before, after = rates[("HRV", dt.date(2022, 12, 1))], rates[("HRV", dt.date(2023, 1, 1))]  # Croatia joined
    assert before == (None, None) and after == (rates[("EMU", dt.date(2023, 1, 1))][0], True)


def test_the_location_dimension_joins_to_every_fact(run):
    ctx = run()
    assert ctx.rows(
        "SELECT country_code, country_name, iso2, is_group, euro_since, rate_country_code "
        f"FROM {GOLD}.dim_country WHERE country_code IN ('EMU', 'HRV', 'SWE', 'DEU') ORDER BY 1"
    ) == [
        ("DEU", "Germany", "DE", False, dt.date(1999, 1, 1), "EMU"),
        ("EMU", "Euro area", "XM", True, None, "EMU"),
        ("HRV", "Croatia", "HR", False, dt.date(2023, 1, 1), "EMU"),
        ("SWE", "Sweden", "SE", False, None, "SWE"),
    ]
    assert ctx.rows(f"SELECT central_bank FROM {GOLD}.dim_country WHERE country_code = 'JPN'") == [("Bank of Japan",)]
    for fact in ("fct_rate_change", "fct_country_month"):
        ((facts,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact}")
        assert facts > 100 and ctx.rows(
            f"SELECT count(*) FROM {GOLD}.{fact} JOIN {GOLD}.dim_country USING (country_code)"
        ) == [(facts,)]


def test_days_without_a_rate_are_no_change(run):
    ctx = run()
    assert ctx.rows(
        "SELECT value, status FROM lakehouse.brz_central_banks.statistics_raw "
        "WHERE area = 'SE: Sweden' AND period = '2026-12-13'"
    ) == [("NaN", "M: Missing value; data cannot exist")]
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_rate_change WHERE country_code = 'SWE' AND changed_on > '2026-11-11'"
    ) == [(0,)]


def test_an_edition_is_stored_once_and_a_newer_one_replaces_values(run):
    first = run()
    count = "SELECT dataset, count(*) FROM lakehouse.brz_central_banks.statistics_raw GROUP BY 1 ORDER BY 1"
    stored = first.rows(count)
    again = run()
    assert again.out[0].message == "these editions are loaded already" and again.rows(BUILT) == first.rows(BUILT)
    assert again.rows(count) == stored
    newer = run(swedish(",2026-12-14,2,", ",2026-12-14,2.25,"))
    assert newer.rows(count) == [*stored[:2], (stored[2][0], 2 * stored[2][1])]  # only the file that changed
    assert [
        (str(d), x)
        for d, x in newer.rows(
            f"SELECT changed_on, direction FROM {GOLD}.fct_rate_change "
            "WHERE country_code = 'SWE' AND changed_on > '2026-12-01' ORDER BY 1"
        )
    ] == [("2026-12-14", "raise"), ("2026-12-15", "cut")]


@pytest.mark.parametrize(
    "old, new, reason",
    [
        (",2026-12-14,2,", ",2026-12-14,two,", "not a number"),
        (",2026-12-14,2,", ",2026-12-14,-99,", "impossible rate"),
        (",2026-12-14,", ",2026-14-14,", "unreadable period"),
        (",SE: Sweden,", ",ZZ: Nowhere,", "unknown country"),
    ],
)
def test_bad_rows_are_set_aside(run, old, new, reason):
    ctx = run(swedish(old, new))
    ((found,),) = ctx.rows("SELECT reason FROM lakehouse.slv_central_banks.rejects")
    assert found == reason


def test_figures_that_contradict_those_of_the_bis_stop_the_run(run):
    before = run().rows(BUILT)
    wrong = edited("policy_rates", lambda x: re.sub(r"(,JP: Japan,20[\d-]{8}),[^,]+,", r"\1,9,", x))  # only the days
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(wrong)
    assert Ctx(run.catalog, {}).rows(BUILT) == before
    wrong = edited("consumer_prices", lambda x: re.sub(r'(,JP: Japan,"628[^"]*",20[\d-]{5}),[^,]+,', r"\1,9,", x))
    with pytest.raises(DataQualityError, match="do not fit together"):
        run({**FILES, **{"consumer_prices": wrong["consumer_prices"]}})
    wrong = edited(
        "house_prices", lambda x: re.sub(r'(,US: United States,N[^"]*"628[^"]*",20[\d-]{2}-Q1),[^,]+,', r"\1,9,", x)
    )
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(wrong)
    assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_house_prices_are_those_of_the_bis(run):
    ctx = run()
    delivered = dict(
        ctx.rows(
            "SELECT split_part(price_kind, ':', 1) || split_part(unit, ':', 1), value::DOUBLE "
            "FROM lakehouse.brz_central_banks.statistics_raw "
            "WHERE dataset = 'house_prices' AND area = 'SE: Sweden' AND period = '2026-Q3'"
        )
    )
    ((day, prices, change, real, real_change, below),) = ctx.rows(
        f"SELECT * EXCLUDE (country_code) FROM {GOLD}.fct_country_quarter WHERE country_code = 'SWE' "
        "ORDER BY quarter_end DESC LIMIT 1"
    )
    assert day == dt.date(2026, 9, 30) and below <= 0
    assert delivered == {"N628": prices, "N771": change, "R628": real, "R771": real_change}
    # Every quarter joins to its country. The world has house prices and no rate. A group without a code is left out.
    ((facts,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_country_quarter")
    assert facts > 900 and ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_country_quarter JOIN {GOLD}.dim_country USING (country_code)"
    ) == [(facts,)]
    assert ctx.rows(
        f"SELECT country_name, is_group, rate_country_code, last_house_quarter FROM {GOLD}.dim_country "
        "WHERE country_code = 'WLD'"
    ) == [("World", True, None, dt.date(2026, 6, 30))]


def test_an_installation_without_house_prices_gets_them(run):
    """1.24.0 had two files, and its Bronze table no column for the kind of price."""
    first = run()
    bronze = first.catalog.load_table("brz_central_banks.statistics_raw")
    bronze.delete("dataset = 'house_prices'")
    with bronze.update_schema(allow_incompatible_changes=True) as change:
        change.delete_column("price_kind")
    again = run()
    assert again.out[0].message.endswith("rows: house_prices")
    built = f"SELECT count(*), sum(real_price_index_2010) FROM {GOLD}.fct_country_quarter"
    assert again.rows(built) == first.rows(built) and again.rows(BUILT) == first.rows(BUILT)


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(BUILT)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(edited("policy_rates", lambda x: x.replace(",D: Daily,", ",D: Daily,X", 1)))
    header = unpacked(FILES["consumer_prices"]).splitlines(keepends=True)[0]
    with pytest.raises(DataQualityError, match="consumer_prices of the BIS has no rows"):
        run({**FILES, "consumer_prices": packed(header)})
    assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_an_unknown_format_is_an_error(monkeypatch):
    for body in (b"<html>maintenance</html>", packed("a,b\n1,2\n"), packed("x", "read.me")):
        with pytest.raises(source.SourceError, match="of the BIS"):
            source.read(body, "policy_rates")
    monkeypatch.setattr(source, "LARGEST", 1000)
    with pytest.raises(source.SourceError, match="larger than expected"):
        source.read(FILES["policy_rates"], "policy_rates")


def test_every_country_has_a_code():
    assert len(set(ISO3.values())) == len(ISO3) == 192
    assert len(EURO_SINCE) == 21 and set(EURO_SINCE) <= set(ISO3.values())
