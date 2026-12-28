"""Medicines: what they cost US pharmacies, each month since 2013 → Bronze → Silver → Gold (ADR-0228).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_medicines.price_lists_raw``       the last price list of each month, as delivered, as text
* ``slv_medicines.product_month``         typed, one row for each package that is sold and month
* ``gld_medicines.dim_medicine``          each medicine: its newest price, how it changed, and that of its generic
* ``gld_medicines.fct_medicine_month``    the price of each medicine in each month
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
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.expressions import EqualTo
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

RAW, PRODUCTS = "brz_medicines.price_lists_raw", "slv_medicines.product_month"
MEDICINE, MEDICINE_MONTH = "gld_medicines.dim_medicine", "gld_medicines.fct_medicine_month"
SOURCE = "https://data.medicaid.gov/nadac"
CREDIT = "Source: National Average Drug Acquisition Cost (NADAC), US Centers for Medicare & Medicaid Services"
KEPT = 0.95  # a new load has at least this share of the rows of the last one

Column = tuple[str, Any, str]
_TEXT, _INT, _NUM, _YES, _DAY = StringType(), IntegerType(), DoubleType(), BooleanType(), DateType()
_META: list[Column] = [
    ("_batch_id", _TEXT, "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


BY_YEAR = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="year"))
RAW_SCHEMA = _schema(
    [
        ("year", _INT, "Year of the file"),
        ("file", _TEXT, "File it came from. Its name has the day of the newest list"),
        *((c, _TEXT, "As delivered") for c in source.COLUMNS),
        *_META,
    ]
)

_WHAT = "Medicine with its strength and form, in capitals as in the source, such as ATORVASTATIN 20 MG TABLET"
_NAME: Column = (
    "name",
    _TEXT,
    "Name without strength and form, such as Atorvastatin, Lipitor or Ozempic. To find a medicine, filter on this. "
    "One name has several strengths and forms, so do not average their prices",
)
_KIND: Column = ("kind", _TEXT, "Brand or Generic. A copy of a medicine without the name of a brand is a Generic")
_UNIT: Column = (
    "unit",
    _TEXT,
    "What the price is for: one piece (a tablet, capsule or inhaler), one milliliter (liquids and injections) or one "
    "gram (creams). Compare only prices of the same unit",
)
_PRICE = "Average that pharmacies pay to buy one unit, in US dollars, before discounts. Not the price for patients"
_SURVEY = (
    "From April 2024 to March 2025 most prices in the lists jumped by up to a sixth from month to month. That is most "
    "likely the survey and not the market, so do not read a trend from changes to or from those months"
)
_YEAR_AGO = "against the same month one year before, in percent, of the packages sold in both. Below zero: cheaper"
_GONE = "Empty: not in the newest list"
SILVER_SCHEMA = _schema(
    [
        ("product_code", _TEXT, "National Drug Code (NDC) of 11 digits: maker, medicine and package"),
        ("month", _DAY, "First day of the month"),
        ("as_of_date", _DAY, "Day of the price list, the last one of the month"),
        ("description", _TEXT, "Medicine with strength and form, as in this list"),
        ("price_usd", _NUM, _PRICE),
        ("price_since", _DAY, "Day since when this price is in the lists"),
        _UNIT,
        _KIND,
        ("over_the_counter", _YES, "Sold without a prescription"),
        ("generic_price_usd", _NUM, "For a brand: the price of its generic for one unit"),
        *_META,
    ],
    key=2,
)
# Table: columns, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    MEDICINE: (
        _schema(
            [
                ("medicine", _TEXT, _WHAT),
                _NAME,
                _KIND,
                ("over_the_counter", _YES, "Sold without a prescription"),
                _UNIT,
                ("price_usd", _NUM, f"Newest price. {_PRICE}"),
                ("as_of_date", _DAY, "Day of the newest price list that has the medicine"),
                ("is_current", _YES, "The medicine is in the newest list. Filter on this for prices of today"),
                ("change_1y_pct", _NUM, f"Newest price {_YEAR_AGO}. {_GONE}"),
                (
                    "change_5y_pct",
                    _NUM,
                    f"Newest price against five years before, in percent, of the packages sold in both. {_GONE}",
                ),
                (
                    "generic",
                    _TEXT,
                    "For a brand: the generic that it is compared with, such as LORAZEPAM 1 MG TABLET for ATIVAN 1 MG "
                    "TABLET. Worked out from equal prices in the lists. Empty: not found",
                ),
                (
                    "generic_price_usd",
                    _NUM,
                    "For a brand that has a generic: the price of the generic for one unit. Empty for others",
                ),
                (
                    "times_generic_price",
                    _NUM,
                    "How many times the price of its generic the brand costs, such as 684 for Lipitor. Empty: no "
                    "generic, or not in the newest list",
                ),
                ("products", _INT, "Packages of all makers in the newest list"),
                ("first_month", _DAY, "First month with a price. The lists begin in November 2013"),
                ("last_month", _DAY, "Last month with a price"),
            ],
            key=1,
        ),
        "Medicines of US pharmacies: one row for each strength and form, with the newest price, how it changed in one "
        f"and five years, and what the generic costs. {CREDIT}",
        rules.MEDICINE,
    ),
    MEDICINE_MONTH: (
        _schema(
            [
                ("medicine", _TEXT, f"{_WHAT}. Joins to dim_medicine"),
                ("month", _DAY, "First day of the month"),
                ("year", _INT, "Year"),
                ("as_of_date", _DAY, "Day of the price list, the last one of the month"),
                _NAME,
                _KIND,
                _UNIT,
                ("price_usd", _NUM, f"{_PRICE}. The middle of all packages"),
                ("lowest_price_usd", _NUM, "Lowest price of a package, for one unit"),
                ("highest_price_usd", _NUM, "Highest price of a package, for one unit"),
                ("change_1y_pct", _NUM, f"Price {_YEAR_AGO}. {_SURVEY}"),
                ("generic_price_usd", _NUM, "For a brand that has a generic: the price of the generic for one unit"),
                ("products", _INT, "Packages of all makers in the list"),
            ],
            key=2,
        ),
        f"What each medicine cost US pharmacies in each month since November 2013, for one unit. {_SURVEY}. {CREDIT}",
        rules.MEDICINE_MONTH,
    ),
}


# ---------------------------------------------------------------------------------------------- steps
def _stamped(rows: pa.Table, **values: Any) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (values | {"_ingested_at": now}).items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_medicines", {"comment": f"Bronze: medicine prices as delivered. {CREDIT}"})
    comment = {"comment": f"The last price list of each month as delivered. {CREDIT}"}
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, BY_YEAR, properties=comment)
    known = {r["file"] for r in ctx.sql(f"SELECT DISTINCT file FROM {_t(RAW)}").to_pylist()}  # noqa: S608
    s, n, new = get_settings(), 0, []
    with source.client(transport) as http:
        for file in source.files(http, s.medicaid_url.rstrip("/"), wait_s):
            if file.path in known:
                continue
            rows = source.rows(http, s.medicaid_files_url.rstrip("/"), file, wait_s)
            if not rows.num_rows:
                raise DataQualityError(f"{file.path} is empty")
            tbl.overwrite(
                conform(
                    _stamped(rows, year=pa.scalar(file.year, pa.int32()), file=file.path, _batch_id=ctx.run_id), tbl
                ),
                overwrite_filter=EqualTo("year", file.year),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
            ctx.log(f"{file.year}: {rows.num_rows} rows")
            n, new = n + rows.num_rows, [*new, str(file.year)]
    ctx.lineage([SOURCE], [RAW])
    return StepOutcome(rows_in=n, rows_out=n, message=f"new: {', '.join(new)}" if new else "no list is new")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_medicines", {"comment": f"Silver: medicine prices, typed. {CREDIT}"})
    comment = f"The price of each package in the last list of each month. {CREDIT}"
    tbl = ensure_table(ctx.catalog, PRODUCTS, SILVER_SCHEMA, properties={"comment": comment})
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(PRODUCTS)}").to_pylist()[0]["n"]  # noqa: S608
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT {', '.join(source.COLUMNS)} FROM {_t(RAW)}"))  # noqa: S608
    con.execute(f"CREATE TABLE all_products AS {sql.SILVER_SQL}")
    con.unregister("raw")
    ((total, good, gap),) = con.sql(
        f"SELECT count(*), count(*) FILTER ({sql.GOOD}), (SELECT max(date_diff('month', b, month)) FROM (SELECT month, "  # noqa: S608
        "lag(month) OVER (ORDER BY month) AS b FROM (SELECT DISTINCT month FROM all_products))) FROM all_products"
    ).fetchall()
    checks = [
        ctx.quality(PRODUCTS, "a price, unit and kind in 99% of the rows", good >= 0.99 * total, good, f"of {total}"),
        ctx.quality(PRODUCTS, "no month is missing", (gap or 1) == 1, gap, 1),
        ctx.quality(PRODUCTS, "no large part got lost", good >= KEPT * before, good, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{good} of {total} rows have a price, unit and kind, {before} were there before, and the longest step "
            f"from one list to the next is {gap} months"
        )
    rows = con.sql(f"SELECT * FROM all_products WHERE {sql.GOOD}").to_arrow_table()  # noqa: S608
    tbl.overwrite(conform(_stamped(rows, _batch_id=ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [PRODUCTS])
    return StepOutcome(rows_in=total, rows_out=good, message=f"{good} prices")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_medicines", {"comment": f"Gold: what medicines cost US pharmacies. {CREDIT}"})
    con = duckdb.connect()
    con.register("products", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(PRODUCTS)}"))  # noqa: S608
    con.execute(sql.PREPARE_SQL)
    con.execute(f"CREATE TABLE months AS {sql.MONTH_SQL}")
    ready = {
        MEDICINE: con.sql(sql.MEDICINE_SQL).to_arrow_table(),
        MEDICINE_MONTH: con.sql("SELECT * FROM months ORDER BY medicine, month").to_arrow_table(),
    }
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([PRODUCTS], list(GOLD))
    ((day, now),) = con.sql(
        "SELECT max(as_of_date), count(*) FILTER (month = (SELECT max(month) FROM months)) FROM months"
    ).fetchall()
    return StepOutcome(
        rows_in=ready[MEDICINE_MONTH].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(MEDICINE).current_snapshot().snapshot_id,
        message=f"{now:,} medicines have a price on {day}",
    )


pipeline = Pipeline(
    name="medicines_medallion",
    title="Prices of medicines in US pharmacies: Bronze → Silver → Gold",
    description="Loads what US pharmacies pay for each medicine, from the weekly price lists of Medicaid (NADAC) since "
    "November 2013. Builds each medicine with its newest price, how it changed in one and five years, and how many "
    "times more a brand costs than its generic, and the price in each month in Gold.",
    domain="medicines",
    example="Which brands cost most compared with their generic?",
    refresh=Refresh("0 11 * * 4"),
    joins=(Join(MEDICINE_MONTH, MEDICINE, "medicine"),),
    topics=(
        "pharmacy",
        "pharmacies",
        "medicine prices",
        "price of medicines",
        "generic",
        "generics",
        "insulin",
        "ozempic",
        "tablet",
        "tablets",
        "over the counter",
        "nadac",
    ),
    steps=[
        Step("ingest", "Download the price lists that are new", ingest, [SOURCE], [RAW]),
        Step("refine", "Check the price of each package", refine, [RAW], [PRODUCTS]),
        Step("build_gold", "Put packages together by medicine", build_gold, [PRODUCTS], list(GOLD)),
    ],
)
