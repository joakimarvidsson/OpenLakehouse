"""Agriculture medallion pipeline: harvests, trade and stocks from the USDA → Bronze → Silver → Gold (ADR-0122).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_agriculture.psd_raw``            every edition as delivered, as text, with metadata (append-only)
* ``slv_agriculture.balances``           one checked balance for each product, country and year, in tonnes
* ``slv_agriculture.rejects``            balances of the newest edition that were set aside, with the reason
* ``gld_agriculture.dim_country``        every country, with its region and ISO code
* ``gld_agriculture.dim_product``        every product, with its group and the price series that fits
* ``gld_agriculture.fct_product_country_year``  the balance, yields, shares and changes; joins to both dimensions

An edition corrects earlier years. So Silver takes the years of the newest edition, and earlier editions stay in Bronze.
An edition that is loaded already is not stored again.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Join,
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.expressions import GreaterThanOrEqual
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .countries import COUNTRIES, GROUPS
from .products import PRICES, group
from .rules import FACT_CONTRACT, SILVER_CONTRACT
from .transforms import AMOUNTS, COUNTRY_SQL, FACT_SQL, PRODUCT_SQL, SILVER_SQL, TONNES

BRONZE = "brz_agriculture.psd_raw"
SILVER = "slv_agriculture.balances"
REJECTS = "slv_agriculture.rejects"
DIM_COUNTRY = "gld_agriculture.dim_country"
DIM_PRODUCT = "gld_agriculture.dim_product"
FACT = "gld_agriculture.fct_product_country_year"
SOURCE = "https://apps.fas.usda.gov/psdonline/downloads/psd_alldata_csv.zip"
CREDIT = "Source: US Department of Agriculture, Foreign Agricultural Service, Production, Supply and Distribution"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_PRODUCT: Column = ("product_code", StringType(), "The USDA's code of the product")
_COUNTRY: Column = ("country_code", StringType(), "The USDA's code of the country. It is not the ISO code")
_YEAR: Column = (
    "market_year",
    LongType(),
    "Year in which the market year of the product begins. The newest is a forecast",
)
_AMOUNTS: dict[str, str] = {
    "beginning_stocks": "In store when the year began, tonnes",
    "production": "Harvested or made in the country, tonnes",
    "imports": "Bought from other countries, tonnes",
    "total_supply": "Beginning stocks, production and imports, tonnes",
    "exports": "Sold to other countries, tonnes",
    "ending_stocks": "In store when the year ended, tonnes",
    "total_use": "Everything that was used, sold abroad or stored, tonnes",
}
_AREA: Column = ("area_ha", DoubleType(), "Harvested area in hectares, for crops")
_UPDATED: Column = ("updated", DateType(), "Month in which the USDA last changed the row")


def _amount(name: str) -> Column:
    return f"{name}_t", DoubleType(), _AMOUNTS[name]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [(ours, StringType(), f"As delivered: {theirs}") for ours, theirs in source.COLUMNS.items()]
    + [("edition", StringType(), "Which file, and from which year"), ("_source", StringType(), CREDIT), *_META]
)
SILVER_SCHEMA = _schema(
    [
        _PRODUCT,
        _COUNTRY,
        _YEAR,
        ("product", StringType(), "Name of the product"),
        ("country", StringType(), "Name of the country"),
        *[_amount(n) for n in AMOUNTS],
        _AREA,
        _UPDATED,
        *_META,
    ],
    key=3,
)
REJECTS_SCHEMA = _schema(
    [
        ("product", StringType(), "Which product"),
        ("country", StringType(), "Which country"),
        ("market_year", StringType(), "Year as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
COUNTRY_SCHEMA = _schema(
    [
        ("country_code", StringType(), "The USDA's code. The key that fct_product_country_year joins to"),
        ("country_name", StringType(), "Name of the country, or of a group such as European Union"),
        ("iso3", StringType(), "ISO 3166 code, such as FRA. Empty for groups and countries that no longer exist"),
        ("region", StringType(), "Part of the world, such as South Asia"),
        (
            "is_group",
            BooleanType(),
            "Several countries in one row. Its members have no rows for the same goods and years",
        ),
        ("first_year", LongType(), "First loaded year"),
        ("last_year", LongType(), "Last loaded year. An early one: a member of a group since then, or gone"),
        ("products", LongType(), "Number of products with a row"),
    ],
    key=1,
)
PRODUCT_SCHEMA = _schema(
    [
        ("product_code", StringType(), "The USDA's code. The key that fct_product_country_year joins to"),
        ("product_name", StringType(), "Name of the product"),
        ("product_group", StringType(), "Such as Grains, Oilseeds or Dairy"),
        (
            "price_commodity",
            StringType(),
            "World price that fits best: joins to gld_commodities.dim_commodity on commodity. Empty: none",
        ),
        (
            "is_local_year",
            BooleanType(),
            "The goods of Argentina and Brazil again, by their own market year: leave out of sums over products",
        ),
        ("first_year", LongType(), "First loaded year"),
        ("last_year", LongType(), "Last loaded year"),
        ("countries", LongType(), "Number of countries with a row"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("product_code", StringType(), "Which product: joins to dim_product"),
        ("country_code", StringType(), "Which country: joins to dim_country"),
        _YEAR,
        _AREA,
        _amount("production"),
        _amount("imports"),
        _amount("exports"),
        ("domestic_use_t", DoubleType(), "What the country used itself, with losses, tonnes"),
        _amount("beginning_stocks"),
        _amount("ending_stocks"),
        ("production_t_per_ha", DoubleType(), "Production for each harvested hectare, tonnes"),
        ("share_of_world_production", DoubleType(), "Share of what all countries produced that year, 0.1 = 10%"),
        ("stocks_to_use", DoubleType(), "Ending stocks compared with use and exports of the year, 0.1 = 10%"),
        ("production_change", DoubleType(), "Change of production to the year before, 0.01 = 1%"),
        _UPDATED,
    ],
    key=3,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def _newest() -> str:
    return f"SELECT * FROM {_t(BRONZE)} WHERE _ingested_at = (SELECT max(_ingested_at) FROM {_t(BRONZE)})"


def _check(p: dict[str, Any]) -> None:
    if not 1960 <= int(p["from_year"]) <= dt.date.today().year:
        raise ValueError("from_year must be from 1960 to this year")


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    from_year = int(ctx.params["from_year"])
    ensure_namespace(ctx.catalog, "brz_agriculture", {"comment": f"Bronze: balances as delivered. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"Every edition as delivered. {CREDIT}"}
    )
    ctx.log(f"Asking the USDA for all goods and countries from {from_year} on")
    found = source.fetch(get_settings().usda_psd_url, from_year)
    n = found.rows.num_rows
    if not ctx.quality(BRONZE, "the file has rows", n > 0, n, "> 0"):
        raise DataQualityError(f"The USDA's file has no rows from {from_year} on")
    edition = f"{found.digest[:16]} from {from_year}"
    before = ctx.sql(f"SELECT any_value(edition) AS edition FROM ({_newest()})").to_pylist()[0]["edition"]
    if before == edition:
        return StepOutcome(rows_in=n, rows_out=0, message="this edition is loaded already")
    rows, now = found.rows, dt.datetime.now(dt.UTC)
    for name, value in (("edition", edition), ("_source", SOURCE), ("_batch_id", ctx.run_id)):
        rows = rows.append_column(name, pa.repeat(value, n))
    rows = rows.append_column("_ingested_at", pa.repeat(pa.scalar(now, pa.timestamp("us", tz="UTC")), n))
    tbl.append(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} rows")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_agriculture", {"comment": f"Silver: checked balances in tonnes. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Balances in tonnes. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog,
        REJECTS,
        REJECTS_SCHEMA,
        properties={"comment": "Balances of the newest edition that were set aside"},
    )
    con = duckdb.connect()
    con.register("batch", ctx.sql(_newest()))
    con.register("units", pa.table({"unit": list(TONNES), "tonnes": list(TONNES.values())}))
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT * EXCLUDE (raw_year, reason) FROM sorted WHERE reason IS NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT product, country, raw_year AS market_year, reason, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    since = con.execute("SELECT min(market_year) FROM sorted").fetchall()[0][0]
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)} WHERE market_year >= {since or 0}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 5% of the balances set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no balances got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} balances broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} balances aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    rejects.overwrite(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl.overwrite(
        conform(good, tbl),
        overwrite_filter=GreaterThanOrEqual("market_year", since),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} balances, {bad.num_rows} set aside")


def _references(codes: list[str]) -> tuple[pa.Table, pa.Table]:
    """What this package knows about countries and products, as tables."""
    regions = [
        {"country_code": c, "region": region, "iso3": iso, "is_group": c in GROUPS}
        for c, (region, iso) in (COUNTRIES | {"ZZ": ("Other", None)}).items()
    ]
    goods = [{"product_code": c, "product_group": group(c), "price_commodity": PRICES.get(c)} for c in codes]
    text = pa.string()
    return (
        pa.Table.from_pylist(
            regions, pa.schema([("country_code", text), ("region", text), ("iso3", text), ("is_group", pa.bool_())])
        ),
        pa.Table.from_pylist(
            goods, pa.schema([("product_code", text), ("product_group", text), ("price_commodity", text)])
        ),
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_agriculture", {"comment": f"Gold: farm goods by country and year. {CREDIT}"})
    tables = {
        DIM_COUNTRY: (COUNTRY_SCHEMA, f"Countries and groups of countries. {CREDIT}"),
        DIM_PRODUCT: (PRODUCT_SCHEMA, f"Farm goods. {CREDIT}"),
        FACT: (
            FACT_SCHEMA,
            "Harvests, trade and stocks by product, country and year, in tonnes. Join dim_country on country_code and "
            f"dim_product on product_code. Yields, shares and changes are calculated. {CREDIT}",
        ),
    }
    found = {i: ensure_table(ctx.catalog, i, s, properties={"comment": c}) for i, (s, c) in tables.items()}
    con = duckdb.connect()
    con.register("balances", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    codes = [r[0] for r in con.execute("SELECT DISTINCT product_code FROM balances").fetchall()]
    regions, goods = _references(codes)
    con.register("regions", regions)
    con.register("goods", goods)
    for name, sql in (("facts", FACT_SQL), ("countries", COUNTRY_SQL), ("products", PRODUCT_SQL)):
        con.execute(f"CREATE TABLE {name} AS {sql}")
    facts = con.sql("SELECT * FROM facts ORDER BY product_code, country_code, market_year").to_arrow_table()
    n = con.execute("SELECT count(*) FROM balances").fetchall()[0][0]
    lost = con.execute(
        "SELECT count(*) FROM facts f WHERE NOT EXISTS (FROM countries c WHERE c.country_code = f.country_code) "
        "OR NOT EXISTS (FROM products p WHERE p.product_code = f.product_code)"
    ).fetchall()[0][0]
    new = con.execute(
        "SELECT coalesce(string_agg(country_name, ', '), '') FROM countries "
        "WHERE region = 'Other' AND country_code <> 'ZZ'"
    ).fetchall()[0][0]
    ctx.quality(DIM_COUNTRY, "every country has a region", not new, new or "all", "all", warn_only=True)
    checks = [
        ctx.quality(FACT, "one row for each checked balance", facts.num_rows == n > 0, facts.num_rows, n),
        ctx.quality(FACT, "every country and product is in its dimension", lost == 0, lost, 0),
    ]
    if not all(checks):
        raise DataQualityError("the facts and the dimensions do not fit together")
    validate(ctx, FACT, FACT_CONTRACT, facts)
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without them in between.
    for ident, rows in (
        (DIM_COUNTRY, con.sql("SELECT * FROM countries ORDER BY country_code").to_arrow_table()),
        (DIM_PRODUCT, con.sql("SELECT * FROM products ORDER BY product_code").to_arrow_table()),
        (FACT, facts),
    ):
        found[ident].overwrite(conform(rows, found[ident]), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], [DIM_COUNTRY, DIM_PRODUCT, FACT])
    return StepOutcome(
        rows_in=n,
        rows_out=facts.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{facts.num_rows} balances of {len(codes)} products",
    )


pipeline = Pipeline(
    name="agriculture_medallion",
    title="Farm goods: Bronze → Silver → Gold",
    description="Loads harvests, trade and stocks of about 60 farm goods in over 200 countries from the US Department "
    "of Agriculture, and builds a country dimension, a product dimension and a yearly fact table in Gold.",
    domain="agriculture",
    example="Which countries have the largest coffee harvest?",
    refresh=Refresh("0 7 * * 1"),
    joins=(
        Join(FACT, DIM_PRODUCT, "product_code"),
        Join(FACT, DIM_COUNTRY, "country_code"),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "iso3", "country_code"),
        Join(DIM_PRODUCT, "gld_commodities.dim_commodity", "price_commodity", "commodity"),
    ),
    topics=(
        "harvest",
        "crop",
        "farm goods",
        "corn",
        "wheat",
        "rice",
        "soybean",
        "coffee",
        "cotton",
        "sugar",
        "barley",
        "grain",
        "livestock",
        "meat production",
        "usda",
        "agriculture",
    ),
    params=[Param("from_year", "integer", 2000, "First year to load. The data begins in 1960")],
    steps=[
        Step("ingest", "Download the newest edition and append it", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Turn amounts into balances in tonnes and check them", refine, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the country and product dimensions and the facts",
            build_gold,
            [SILVER],
            [DIM_COUNTRY, DIM_PRODUCT, FACT],
        ),
    ],
    validate=_check,
)
