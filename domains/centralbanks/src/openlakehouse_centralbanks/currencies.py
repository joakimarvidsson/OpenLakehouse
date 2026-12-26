"""Currencies medallion pipeline: what each currency is worth, from the Bank for International Settlements (BIS) →
Bronze → Silver → Gold (ADR-0164).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_currencies.rates_raw``         months and years of two files as delivered, as text, one set for each edition
* ``slv_currencies.observations``      one checked value for each figure, country and month or year
* ``slv_currencies.areas``             countries and their currency, as the newest editions describe them
* ``slv_currencies.rejects``           rows that were set aside, with the reason
* ``gld_currencies.dim_currency``      each currency, and whose rate stands for it
* ``gld_currencies.dim_country``       location dimension: countries and the currency that they pay with
* ``gld_currencies.fct_currency_month`` what a dollar costs in each currency, and how much the currency gained or lost
* ``gld_currencies.fct_country_month`` what the money of a country buys abroad: effective exchange rates
"""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Headline,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.download import ask
from openlakehouse.quality import validate
from pyiceberg.types import BooleanType, DateType, DoubleType, IntegerType, StringType

from . import source
from .countries import EURO_AREA, ISO3, WEST_AFRICA, WORLD
from .currencies_sql import (
    AREAS_SQL,
    CHECKS_SQL,
    COUNTRY_MONTH_SQL,
    CURRENCY_MONTH_SQL,
    DIM_COUNTRY_SQL,
    DIM_CURRENCY_SQL,
    SILVER_SQL,
)
from .pipeline import _META, CREDIT, Column, _schema, _t
from .rules import COUNTRY_MONEY_CONTRACT, CURRENCY_CONTRACT, CURRENCY_MONTH_CONTRACT, MONEY_CONTRACT

BRONZE = "brz_currencies.rates_raw"
SILVER = "slv_currencies.observations"
AREAS = "slv_currencies.areas"
REJECTS = "slv_currencies.rejects"
DIM_CURRENCY = "gld_currencies.dim_currency"
DIM_COUNTRY = "gld_currencies.dim_country"
CURRENCY_MONTH = "gld_currencies.fct_currency_month"
COUNTRY_MONTH = "gld_currencies.fct_country_month"
SOURCE = "https://data.bis.org/topics/XRU"

_BOTH = {
    "frequency": "FREQ:Frequency",
    "area": "REF_AREA:Reference area",
    "period": "TIME_PERIOD:Time period or range",
    "value": "OBS_VALUE:Observation Value",
    "status": "OBS_STATUS:Observation Status",
}
FILES: dict[str, tuple[str, dict[str, str]]] = {
    "us_dollar": (
        "WS_XRU_csv_flat.zip",
        _BOTH | {"currency": "CURRENCY:Currency", "collection": "COLLECTION:Collection"},
    ),
    "effective": ("WS_EER_csv_flat.zip", _BOTH | {"kind": "EER_TYPE:Type", "basket": "EER_BASKET:Basket"}),
}
COLUMNS = (*_BOTH, "currency", "collection", "kind", "basket")

BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "us_dollar (what a dollar costs) or effective (against all trading partners)"),
        *((c, StringType(), "As delivered") for c in COLUMNS),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
_COUNTRY: Column = (
    "country_code",
    StringType(),
    f"ISO code of three letters, such as SWE. {EURO_AREA} is the euro area. Joins to dim_country",
)
_CURRENCY: Column = ("currency_code", StringType(), "ISO code of the currency, such as SEK. Joins to dim_currency")
_MONTH: list[Column] = [
    ("month", DateType(), "First day of the month"),
    ("month_end", DateType(), "Last day of the month"),
]
SILVER_SCHEMA = _schema(
    [
        ("item", StringType(), "What the value is, such as per_usd or real_index: never mix them"),
        _COUNTRY,
        ("period_start", DateType(), "First day of the month or year"),
        ("value", DoubleType(), "Units of the currency for a dollar, or an index with 2020 = 100"),
        *_META,
    ],
    key=3,
)
_ABOUT: list[Column] = [
    _COUNTRY,
    ("country_name", StringType(), "Name in English"),
    ("iso2", StringType(), "Code of two letters, as the BIS writes it. XM is the euro area"),
    ("is_group", BooleanType(), "The euro area or the West African union, not a country"),
    _CURRENCY,
    ("currency_name", StringType(), "Name of the currency"),
]
AREAS_SCHEMA = _schema([*_ABOUT, *_META], key=1)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "us_dollar or effective"),
        ("area", StringType(), "Country as delivered"),
        ("period", StringType(), "Period as delivered"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
GOLD: dict[str, tuple[Any, str]] = {
    DIM_CURRENCY: (
        _schema(
            [
                _CURRENCY,
                ("currency_name", StringType(), "Name in English"),
                ("country_code", StringType(), f"Whose rate stands for the currency: {EURO_AREA} for the euro"),
                ("country_name", StringType(), "Its name"),
                ("countries", IntegerType(), "How many countries pay with it today, as far as the BIS knows"),
                ("first_month", DateType(), "First month with a rate"),
                ("last_month", DateType(), "Newest month with a rate. Some countries report late or no longer"),
            ],
            key=1,
        ),
        f"Currencies of the world. Join on currency_code. {CREDIT}",
    ),
    DIM_COUNTRY: (
        _schema(_ABOUT, key=1),
        f"Countries and the currency that they pay with today. Join on country_code. {CREDIT}",
    ),
    CURRENCY_MONTH: (
        _schema(
            [
                _CURRENCY,
                *_MONTH,
                ("per_usd", DoubleType(), "What a US dollar costs in this currency, average of the month"),
                ("per_usd_end", DoubleType(), "The same at the end of the month"),
                ("change_1m_pct", DoubleType(), "What the currency gained against the dollar in a month, %"),
                (
                    "change_1y_pct",
                    DoubleType(),
                    "What the currency gained against the dollar in a year, %. Below 0: it lost value. Empty when the "
                    "currency got a new unit in between",
                ),
                ("change_5y_pct", DoubleType(), "The same in five years, %"),
            ],
            key=2,
        ),
        "What each currency is worth in US dollars by month, one row for each currency. For days, the main currencies "
        f"are in gld_markets. Join dim_currency on currency_code. {CREDIT}; changes are calculated here",
    ),
    COUNTRY_MONTH: (
        _schema(
            [
                _COUNTRY,
                *_MONTH,
                (
                    "effective_index",
                    DoubleType(),
                    "The currency against those of 64 trading partners, by how much they trade, 2020 = 100",
                ),
                ("effective_change_1y_pct", DoubleType(), "The same compared with a year before, %"),
                (
                    "real_index",
                    DoubleType(),
                    "The same after inflation here and there, 2020 = 100. Higher: the country became more expensive",
                ),
                ("real_change_1y_pct", DoubleType(), "The same compared with a year before, %"),
                (
                    "real_vs_10y_pct",
                    DoubleType(),
                    "real_index compared with its average of ten years, %. Above 0: expensive for its own history, "
                    "below 0: cheap",
                ),
            ],
            key=2,
        ),
        "Effective exchange rates by month since 1994: the money of 63 countries and the euro area against that of all "
        f"their trading partners. Join dim_country on country_code. {CREDIT}; changes are calculated here",
    ),
}


# ---------------------------------------------------------------------------------------------- steps
def _read(body: bytes, name: str) -> pa.Table:
    """Months and years. Days are a million rows more, and the quarters follow from the months."""
    wanted = FILES[name][1]
    empty = pa.schema([(c, pa.string()) for c in COLUMNS]).empty_table()
    parts = [empty]
    for rows in source.batches(body, f"the file {name} of the BIS", wanted):
        kept = pc.is_in(pc.utf8_slice_codeunits(rows["frequency"], 0, 1), pa.array(["M", "A"]))
        parts.append(rows.filter(kept))
    return pa.concat_tables(parts, promote_options="default")


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_currencies", {"comment": f"Bronze: exchange rates as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = {
        r["dataset"]: r["edition"]
        for r in ctx.sql(
            f"SELECT dataset, arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
        ).to_pylist()
    }
    url, new = get_settings().bis_url.rstrip("/"), []
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    with source.client(transport) as http:
        for name, (file, _) in FILES.items():
            body = ask(http, f"{url}/{file}", f"the file {name} of the BIS", wait_s, follow_redirects=True).content
            digest = hashlib.sha256(body).hexdigest()
            if known.get(name) == digest:
                continue
            rows = _read(body, name)
            n = rows.num_rows
            if not ctx.quality(BRONZE, f"{name} has rows", n > 0, n, "> 0"):
                raise DataQualityError(f"the file {name} of the BIS has no months")
            stamps = {"dataset": name, "edition": digest, "_batch_id": ctx.run_id, "_ingested_at": now}
            for column, value in stamps.items():
                rows = rows.append_column(column, pa.repeat(value, n))
            new.append(rows)
    if not new:
        ctx.log("These editions are loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="these editions are loaded already")
    data = pa.concat_tables(new)
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=data.num_rows, rows_out=data.num_rows, message=f"{data.num_rows} rows")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_currencies", {"comment": f"Silver: checked exchange rates. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked values. {CREDIT}"})
    areas = ensure_table(ctx.catalog, AREAS, AREAS_SCHEMA, properties={"comment": f"Countries. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest editions that were set aside"}
    )
    con = duckdb.connect()
    con.register("countries", pa.table({"iso2": list(ISO3), "iso3": list(ISO3.values())}))
    con.register("groups", pa.table({"country_code": [EURO_AREA, WEST_AFRICA, WORLD]}))
    newest = f"SELECT dataset, max(_ingested_at) FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
    # The basket of 64 trading partners. The one of 27 has fewer countries.
    con.register(
        "batch",
        ctx.sql(
            f"SELECT * FROM {_t(BRONZE)} WHERE (dataset, _ingested_at) IN ({newest}) "  # noqa: S608
            "AND coalesce(basket, 'B:') LIKE 'B:%'"
        ),
    )
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT item, country_code, period_start, value, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT dataset, area, period, raw_value AS value, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 1% of the rows set aside", bad.num_rows < 0.01 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no values got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, MONEY_CONTRACT, good)
    for table, data in ((rejects, bad), (areas, con.sql(f"{AREAS_SQL} ORDER BY 1").to_arrow_table()), (tbl, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, AREAS, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_currencies", {"comment": f"Gold: what currencies are worth. {CREDIT}"})
    con = duckdb.connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("areas", ctx.sql(f"SELECT * FROM {_t(AREAS)}"))
    con.execute(f"CREATE TABLE currencies AS {DIM_CURRENCY_SQL}")
    built = {
        DIM_CURRENCY: con.sql("SELECT * FROM currencies ORDER BY 1").to_arrow_table(),
        DIM_COUNTRY: con.sql(f"{DIM_COUNTRY_SQL} ORDER BY 1").to_arrow_table(),
        CURRENCY_MONTH: con.sql(f"{CURRENCY_MONTH_SQL} ORDER BY 1, 2").to_arrow_table(),
        COUNTRY_MONTH: con.sql(f"{COUNTRY_MONTH_SQL} ORDER BY 1, 2").to_arrow_table(),
    }
    ((values, years, off),) = con.execute(CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(
            CURRENCY_MONTH,
            "the months of a year are the BIS's own rate of the year",
            years > 0 and off <= 0.01 * years,
            f"{off} of {years} differ",
            "at most 1%",
        ),
        ctx.quality(
            COUNTRY_MONTH, "effective rates are there", built[COUNTRY_MONTH].num_rows > 0, built[COUNTRY_MONTH].num_rows
        ),
    ]
    if not all(checks):
        raise DataQualityError("the exchange rates of the months and the years do not fit together")
    validate(ctx, DIM_CURRENCY, CURRENCY_CONTRACT, built[DIM_CURRENCY])
    validate(ctx, CURRENCY_MONTH, CURRENCY_MONTH_CONTRACT, built[CURRENCY_MONTH])
    validate(ctx, COUNTRY_MONTH, COUNTRY_MONEY_CONTRACT, built[COUNTRY_MONTH])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, AREAS], list(built))
    return StepOutcome(
        rows_in=values,
        rows_out=built[CURRENCY_MONTH].num_rows + built[COUNTRY_MONTH].num_rows,
        snapshot_id=ctx.catalog.load_table(CURRENCY_MONTH).current_snapshot().snapshot_id,
        message=f"{built[DIM_CURRENCY].num_rows} currencies of {built[DIM_COUNTRY].num_rows} countries, "
        f"{built[CURRENCY_MONTH].num_rows} months of a currency",
    )


pipeline = Pipeline(
    name="currencies_medallion",
    title="Currencies of the world: Bronze → Silver → Gold",
    description="Loads what a US dollar costs in every currency, by month, some since 1791, and effective exchange "
    "rates of 63 countries, also after inflation, from the Bank for International Settlements. Builds dimensions of "
    "currencies and countries, and what each currency gained or lost, in Gold.",
    domain="centralbanks",
    example="Which currencies lost the most against the dollar in a year?",
    refresh=Refresh("40 8 * * 4"),
    headlines=(
        Headline(
            "The US dollar against all currencies",
            COUNTRY_MONTH,
            "effective_index",
            "month",
            "(2020 = 100)",
            "country_code = 'USA'",
        ),
    ),
    joins=(
        Join(CURRENCY_MONTH, DIM_CURRENCY, "currency_code"),
        Join(DIM_COUNTRY, DIM_CURRENCY, "currency_code"),
        Join(COUNTRY_MONTH, DIM_COUNTRY, "country_code"),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "currency",
        "currencies",
        "devaluation",
        "strong dollar",
        "weak dollar",
        "against the dollar",
        "effective exchange rate",
        "real exchange rate",
        "undervalued",
        "overvalued",
    ),
    steps=[
        Step("ingest", "Download two files and append new editions", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE], [SILVER, AREAS, REJECTS]),
        Step(
            "build_gold",
            "Build currencies, countries and their months",
            build_gold,
            [SILVER, AREAS],
            [DIM_CURRENCY, DIM_COUNTRY, CURRENCY_MONTH, COUNTRY_MONTH],
        ),
    ],
)
