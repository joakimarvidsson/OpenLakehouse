"""The agriculture pipeline on a part of the USDA's file of December 2026: five goods in eight countries since 2018
(work of the US government, free of copyright in the United States). ``live.py`` asks the USDA itself."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_agriculture import pipeline as mod
from openlakehouse_agriculture import source
from openlakehouse_agriculture.countries import COUNTRIES, GROUPS
from pyiceberg.catalog.sql import SqlCatalog

ZIPPED = (Path(__file__).parents[3] / "infra/compose/fixtures/usda_psd.zip").read_bytes()
FACTS = "SELECT * FROM lakehouse.gld_agriculture.fct_product_country_year ORDER BY ALL"
CORN, COFFEE, COTTON = "0440000", "0711100", "2631000"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "agriculture_medallion"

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


def edited(change):
    """The file after ``change(rows)``. A row is a dict with the USDA's names of the columns."""
    with zipfile.ZipFile(io.BytesIO(ZIPPED)) as z:
        rows = list(csv.DictReader(io.StringIO(z.read("psd_alldata.csv").decode())))
    rows = change(rows) or rows
    text, out = io.StringIO(), io.BytesIO()
    writer = csv.DictWriter(text, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("psd_alldata.csv", text.getvalue())
    return out.getvalue()


def of(rows, product, country, year, attribute="028"):
    key = (product, country, str(year), attribute)
    return next(r for r in rows if (r["Commodity_Code"], r["Country_Code"], r["Market_Year"], r["Attribute_ID"]) == key)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    fetch = source.fetch

    def go(body=ZIPPED, from_year=2018):
        served = httpx.MockTransport(lambda r: httpx.Response(200, content=body))
        monkeypatch.setattr(source, "fetch", lambda url, year: fetch(url, year, served, 0))
        ctx = Ctx(cat, {"from_year": from_year})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        return ctx

    go.catalog = cat
    return go


def test_balances_become_facts_with_their_country_and_product(run):
    ctx = run()
    # Corn of the United States in 2024, against the USDA's own numbers.
    assert ctx.rows(
        "SELECT area_ha, production_t, imports_t, exports_t, domestic_use_t, beginning_stocks_t, ending_stocks_t, "
        "round(production_t_per_ha, 2), round(share_of_world_production, 4), round(stocks_to_use, 4), "
        "round(production_change, 4) FROM lakehouse.gld_agriculture.fct_product_country_year "
        f"WHERE product_code = '{CORN}' AND country_code = 'US' AND market_year = 2024"
    ) == [
        (
            33_608_000.0,
            378_268_000.0,
            550_000.0,
            72_966_000.0,
            311_240_000.0,  # the USDA's "Domestic Consumption"
            44_792_000.0,
            39_404_000.0,
            11.26,  # the USDA's "Yield"
            round(378268 / 992387, 4),
            round(39404 / (311240 + 72966), 4),
            round(378268 / 389667 - 1, 4),
        )
    ]
    assert ctx.rows(
        "SELECT country_code, country_name, iso3, region, is_group, last_year "
        "FROM lakehouse.gld_agriculture.dim_country WHERE country_code IN ('CH', 'E4', 'UP')"
    ) == [
        ("CH", "China", "CHN", "East Asia", False, 2026),
        ("E4", "European Union", None, "Europe", True, 2026),
        ("UP", "Ukraine", "UKR", "Europe", False, 2026),
    ]
    assert ctx.rows(
        "SELECT product_name, product_group, price_commodity, is_local_year FROM lakehouse.gld_agriculture.dim_product"
    ) == [
        ("Wheat", "Grains", "wheat_us_hrw", False),
        ("Corn", "Grains", "maize", False),
        ("Coffee, Green", "Coffee", "coffee_arabica", False),
        ("Oilseed, Soybean (Local)", "Oilseeds", None, True),
        ("Cotton", "Cotton", "cotton", False),
    ]
    facts, joined = ctx.rows(
        "SELECT count(*) FROM lakehouse.gld_agriculture.fct_product_country_year UNION ALL SELECT count(*) "
        "FROM lakehouse.gld_agriculture.fct_product_country_year JOIN lakehouse.gld_agriculture.dim_country "
        "USING (country_code) JOIN lakehouse.gld_agriculture.dim_product USING (product_code)"
    )
    assert facts == joined and facts[0] > 200 and all(ctx.checks.values()), ctx.checks


def test_bags_and_bales_become_tonnes(run):
    found = run().rows(
        "SELECT product_code, round(production_t) FROM lakehouse.gld_agriculture.fct_product_country_year "
        "WHERE market_year = 2024 AND "
        f"(product_code, country_code) IN (('{COFFEE}', 'BR'), ('{COTTON}', 'IN')) ORDER BY 1"
    )
    # 65.5 million bags of 60 kg, and 24 million bales of 480 pounds.
    assert found == [(COFFEE, 3_930_000.0), (COTTON, 5_225_384.0)]


def test_the_same_edition_is_stored_once_and_a_corrected_one_counts(run):
    first = run()
    n = first.rows("SELECT count(*) FROM lakehouse.brz_agriculture.psd_raw")
    assert run().out[0].rows_out == 0 and first.rows(FACTS) == run().rows(FACTS)

    def correct(rows):  # one million tonnes more
        for attribute in ("028", "086", "178", "176"):
            row = of(rows, CORN, "US", 2024, attribute)
            row["Value"] = str(float(row["Value"]) + 1000)

    ctx = run(edited(correct))
    q = (
        "SELECT production_t FROM lakehouse.gld_agriculture.fct_product_country_year "
        f"WHERE product_code = '{CORN}' AND country_code = 'US' AND market_year = 2024"
    )
    assert ctx.rows(q) == [(379_268_000.0,)] and len(ctx.rows(FACTS)) == len(first.rows(FACTS))
    assert ctx.rows("SELECT count(*) FROM lakehouse.brz_agriculture.psd_raw") == [(2 * n[0][0],)]


def test_later_years_leave_earlier_ones(run):
    years = (
        "SELECT min(market_year), max(market_year), count(*) FROM lakehouse.gld_agriculture.fct_product_country_year"
    )
    before = run().rows(years)
    assert before[0][:2] == (2018, 2026) and run(from_year=2025).rows(years) == before


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"Value": "-1"}, "negative amount"),
        ({"Value": "?"}, "not a number"),
        ({"Value": "1"}, "the balance does not add up"),
        ({"Unit_Description": "(LOADS)"}, "unknown unit"),
        ({"Attribute_ID": "999"}, "missing amount"),
        ({"Attribute_ID": "057"}, "two values for one amount"),
    ],
)
def test_bad_balances_are_set_aside(run, change, reason):
    ctx = run(edited(lambda rows: of(rows, CORN, "US", 2024).update(change)))
    assert ctx.rows("SELECT product, country, market_year, reason FROM lakehouse.slv_agriculture.rejects") == [
        ("Corn", "United States", "2024", reason)
    ]
    assert ctx.rows(
        "SELECT market_year, production_change IS NULL FROM lakehouse.gld_agriculture.fct_product_country_year "
        f"WHERE product_code = '{CORN}' AND country_code = 'US' AND market_year > 2022 ORDER BY 1"
    ) == [(2023, False), (2025, True), (2026, False)]


def test_animals_and_empty_years_are_left_out(run):
    def change(rows):
        herd = [{**r, "Commodity_Code": "0011000"} for r in rows if r["Commodity_Code"] == CORN]
        for r in rows:
            if (r["Commodity_Code"], r["Country_Code"], r["Market_Year"]) == (CORN, "UP", "2020"):
                r["Value"] = "0"
        return rows + herd

    ctx = run(edited(change))
    assert ctx.rows("SELECT count(*) FROM lakehouse.gld_agriculture.dim_product") == [(5,)]
    q = f"SELECT count(*) FROM lakehouse.slv_agriculture.balances WHERE product_code = '{CORN}' AND country_code = 'UP'"
    assert ctx.rows(q) == [(8,)] and ctx.rows("SELECT count(*) FROM lakehouse.slv_agriculture.rejects") == [(0,)]


def test_a_new_country_is_loaded_and_noted(run):
    def change(rows):
        for r in rows:
            if r["Country_Code"] == "VM":
                r.update(Country_Code="Q9", Country_Name="Atlantis")

    ctx = run(edited(change))
    assert ctx.rows(
        "SELECT country_name, iso3, region, is_group FROM lakehouse.gld_agriculture.dim_country "
        "WHERE country_code = 'Q9'"
    ) == [("Atlantis", None, "Other", False)]
    assert [k for k, ok in ctx.checks.items() if not ok] == ["every country has a region"]


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(FACTS)

    def broken(rows):
        for r in rows[::9]:
            r["Value"] = "?"

    for change in (broken, lambda rows: rows[: len(rows) // 2]):
        with pytest.raises(DataQualityError, match="broke a rule"):
            run(edited(change))
    with pytest.raises(DataQualityError, match="no rows from 2040"):
        run(from_year=2040)
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_an_unknown_format_is_an_error():
    other = io.BytesIO()
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("readme.txt", "moved")
    for body in (b"<html>maintenance</html>", other.getvalue()):
        with pytest.raises(source.SourceError, match="is not the zipped file"):
            source.read(body, 2018)
    renamed = edited(lambda rows: [{("Amount" if k == "Value" else k): v for k, v in r.items()} for r in rows])
    with pytest.raises(source.SourceError, match="no columns Value"):
        source.read(renamed, 2018)


def test_a_file_that_unpacks_to_too_much_is_refused(monkeypatch):
    monkeypatch.setattr(source, "MAX_BYTES", 1000)
    with pytest.raises(source.SourceError, match="larger than expected"):
        source.read(ZIPPED, 2018)


def test_country_codes():
    iso = [c for _, c in COUNTRIES.values() if c]
    assert len(set(iso)) == len(iso) and all(re.fullmatch("[A-Z]{3}", c) for c in iso)
    assert COUNTRIES["AU"] == ("Europe", "AUT") and COUNTRIES["AS"] == ("Oceania", "AUS")
    assert not any(COUNTRIES[c][1] for c in GROUPS if c in COUNTRIES)


def test_parameters():
    assert mod.pipeline.resolve_params({}) == {"from_year": 2000}
    for bad in (1959, 2999):
        with pytest.raises(ValueError, match="from_year must be"):
            mod.pipeline.resolve_params({"from_year": bad})
