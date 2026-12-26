"""Europe medallion pipeline: monthly figures of European economies, from Eurostat → Bronze → Silver → Gold (ADR-0132).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_europe.values_raw``         values as delivered, as text, one set for each edition of a table
* ``slv_europe.observations``       one checked value for each figure, country and month
* ``slv_europe.rejects``            values that were set aside, with the reason
* ``gld_europe.dim_country``        location dimension: name, ISO codes, membership of the EU, since when the euro
* ``gld_europe.dim_indicator``      every figure: topic, unit, Eurostat's table
* ``gld_europe.fct_indicator_month`` one row for each figure, country and month, with changes and rank
* ``gld_europe.fct_country_month``  one row for each country and month, with a column for each figure
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import DataQualityError, Join, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import source
from .indicators import INDICATORS, TABLES
from .places import PLACES
from .rules import FACT_CONTRACT, SILVER_CONTRACT
from .transforms import DIM_COUNTRY_SQL, DIM_INDICATOR_SQL, FACT_SQL, INFLATION_SQL, SILVER_SQL, WIDE_SQL

BRONZE = "brz_europe.values_raw"
SILVER = "slv_europe.observations"
REJECTS = "slv_europe.rejects"
DIM_COUNTRY = "gld_europe.dim_country"
DIM_INDICATOR = "gld_europe.dim_indicator"
FACT = "gld_europe.fct_indicator_month"
WIDE = "gld_europe.fct_country_month"
SOURCE = "https://ec.europa.eu/eurostat"
CREDIT = "Source: Eurostat (prc_hicp_minr, une_rt_m, irt_lt_mcby_m, sts_inpr_m)"
# Eurostat asks to say so where its data was changed.
CHANGED = f"{CREDIT}. Calculated here, for which Eurostat is not responsible"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_INDICATOR: Column = ("indicator", StringType(), "Which figure: joins to dim_indicator")
_CODE: Column = (
    "country_code",
    StringType(),
    "ISO code of three letters, such as SWE. Joins to dim_country, and to gld_countries.dim_country",
)
_MONTH: Column = ("month", DateType(), "First day of the month")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        *((c, StringType(), "As delivered") for c in source.VALUE_COLUMNS),
        ("edition", StringType(), "When Eurostat updated the table"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        _INDICATOR,
        _CODE,
        _MONTH,
        ("value", DoubleType(), "The value, in the unit of dim_indicator"),
        ("flag", StringType(), "Eurostat's marks: p provisional, e estimated, b break, d definition differs"),
        *_META,
    ],
    key=3,
)
REJECTS_SCHEMA = _schema(
    [
        ("indicator", StringType(), "Which figure"),
        ("eurostat_code", StringType(), "Eurostat's code of the country"),
        ("month", StringType(), "Month as delivered"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_COUNTRY: (
        _schema(
            [
                ("country_code", StringType(), "ISO code of three letters, such as SWE. The key the facts join to"),
                ("country_name", StringType(), "Name in English"),
                ("iso2", StringType(), "ISO code of two letters, such as SE. Empty for groups"),
                ("eurostat_code", StringType(), "Eurostat's code, which differs for Greece (EL)"),
                ("is_group", BooleanType(), "The European Union or the euro area. Leave groups out of a sum"),
                ("status", StringType(), "EU member, EFTA member, EU candidate or Group"),
                ("euro_since", IntegerType(), "Year in which it took the euro. Empty when it did not"),
                ("uses_euro", BooleanType(), "A member of the euro area"),
            ],
            key=1,
        ),
        f"Countries of Europe: members of the EU and EFTA, and candidates. Join on country_code. {CREDIT}",
    ),
    DIM_INDICATOR: (
        _schema(
            [
                ("indicator", StringType(), "Name of its column in fct_country_month. The key the facts join to"),
                ("title", StringType(), "What it is"),
                ("topic", StringType(), "Prices, Jobs, Interest or Industry"),
                ("unit", StringType(), "Unit of the value"),
                ("eurostat_table", StringType(), "Eurostat's code of the table"),
                ("first_month", DateType(), "First month with a value"),
                ("last_month", DateType(), "Last month with a value"),
                ("countries", LongType(), "Countries and groups with a value"),
            ],
            key=1,
        ),
        f"What each monthly figure of Europe means, and its unit. {CREDIT}",
    ),
    FACT: (
        _schema(
            [
                _INDICATOR,
                _CODE,
                _MONTH,
                ("value", DoubleType(), "The value, in the unit of dim_indicator"),
                ("change_1m", DoubleType(), "Change since the month before, in the same unit"),
                ("change_1y", DoubleType(), "Change since the same month of the year before, in the same unit"),
                ("rank_in_eu", LongType(), "Place among today's members of the EU, 1 = largest value"),
                ("is_provisional", BooleanType(), "Eurostat marks it as provisional, estimated or uncertain"),
            ],
            key=3,
        ),
        f"One row for each figure, European country and month, with changes and rank. {CHANGED}",
    ),
    WIDE: (
        _schema(
            [
                _CODE,
                _MONTH,
                *((i.name, DoubleType(), f"{i.title}: {i.unit}") for i in INDICATORS),
                ("real_bond_yield_pct", DoubleType(), "bond_yield_pct without inflation_pct"),
                ("industrial_growth_1y_pct", DoubleType(), "Change of industrial_production_index in a year, in %"),
            ],
            key=2,
        ),
        "One row for each European country and month: inflation, unemployment, bond yield and industrial production. "
        f"Join dim_country on country_code, and leave out rows with is_group. {CHANGED}",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def _known(ctx: StepContext) -> dict[str, str]:
    """The newest edition of each figure in Bronze."""
    if not ctx.catalog.table_exists(BRONZE):
        return {}
    rows = ctx.sql(f"SELECT indicator, arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)} GROUP BY 1")
    return {r["indicator"]: r["edition"] for r in rows.to_pylist()}


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    url, known = get_settings().eurostat_url.rstrip("/"), _known(ctx)
    rows: list[dict[str, Any]] = []
    with source.client(transport) as http:
        for table in TABLES:
            edition, found, left_out = source.fetch(http, url, table, wait_s)
            figures = {i.name for i in INDICATORS if i.table == table}
            if missing := figures - {r["indicator"] for r in found}:
                raise DataQualityError(f"Eurostat's table {table} has no values of {', '.join(sorted(missing))}")
            if left_out:
                ctx.log(f"{table}: left out {', '.join(left_out)}, which are no members, EFTA members or candidates")
            if any(known.get(f) != edition for f in figures):
                rows += [{**r, "edition": edition} for r in found]
    if not rows:
        ctx.log("These editions are loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="these editions are loaded already")
    ensure_namespace(ctx.catalog, "brz_europe", {"comment": f"Bronze: figures as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    names = [f.name for f in BRONZE_SCHEMA.fields if not f.name.startswith("_")]
    data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))
    now = dt.datetime.now(dt.UTC)
    data = data.append_column("_batch_id", pa.array([ctx.run_id] * len(rows))).append_column(
        "_ingested_at", pa.array([now] * len(rows), pa.timestamp("us", tz="UTC"))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    figures = {r["indicator"] for r in rows}
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"new editions of {len(figures)} figures")


def _connect() -> duckdb.DuckDBPyConnection:
    """DuckDB with the figures and the places that we know."""
    con = duckdb.connect()
    figures = [
        {"indicator": i.name, "eurostat_table": i.table}
        | {k: getattr(i, k) for k in ("title", "topic", "unit", "low", "high")}
        for i in INDICATORS
    ]
    con.register("indicators", pa.Table.from_pylist(figures))
    con.register("places", pa.Table.from_pylist([p._asdict() for p in PLACES]))
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_europe", {"comment": f"Silver: checked figures. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked figures. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Values of the newest edition that were set aside"}
    )
    con = _connect()
    con.register(
        "batch",
        ctx.sql(
            f"SELECT * FROM {_t(BRONZE)} "  # noqa: S608
            "QUALIFY _ingested_at = max(_ingested_at) OVER (PARTITION BY indicator)"
        ),
    )
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT indicator, country_code, month, value, flag, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT indicator, eurostat_code, raw_month AS month, raw_value AS value, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 5% of the values set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no values got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} values broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} values aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    rejects.overwrite(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl.overwrite(conform(good, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_europe", {"comment": f"Gold: European economies by month. {CREDIT}"})
    con = _connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.execute(f"CREATE TABLE wide AS {WIDE_SQL}")
    n, cells = con.execute("SELECT count(*), count(DISTINCT (country_code, month)) FROM observations").fetchall()[0]
    built = {
        DIM_COUNTRY: con.sql(f"{DIM_COUNTRY_SQL} ORDER BY country_code").to_arrow_table(),
        DIM_INDICATOR: con.sql(f"{DIM_INDICATOR_SQL} ORDER BY indicator").to_arrow_table(),
        FACT: con.sql(f"{FACT_SQL} ORDER BY 1, 2, 3").to_arrow_table(),
        WIDE: con.sql("SELECT * FROM wide ORDER BY country_code, month").to_arrow_table(),
    }
    compared, off = con.execute(INFLATION_SQL).fetchall()[0]
    checks = [
        ctx.quality(FACT, "one row for each checked value", built[FACT].num_rows == n > 0, built[FACT].num_rows, n),
        ctx.quality(
            WIDE, "one row for each country and month", built[WIDE].num_rows == cells, built[WIDE].num_rows, cells
        ),
        ctx.quality(
            WIDE,
            "inflation is what the price index changed by",
            off <= 0.01 * compared,
            f"{off} of {compared} differ",
            "at most 1% by more than 0.1",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the facts, the countries and the figures do not fit together")
    validate(ctx, FACT, FACT_CONTRACT, built[FACT])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without its country in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    return StepOutcome(
        rows_in=n,
        rows_out=built[FACT].num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{len(INDICATORS)} figures, {built[WIDE].num_rows} months of countries",
    )


pipeline = Pipeline(
    name="europe_medallion",
    title="European economies: Bronze → Silver → Gold",
    description="Loads monthly inflation, unemployment, government bond yields and industrial production of the "
    "members of the EU and EFTA and of candidates from Eurostat, and builds a location dimension of countries and two "
    "fact tables in Gold.",
    domain="europe",
    example="Which EU countries have the highest inflation now?",
    refresh=Refresh("40 11 * * 1-5"),
    joins=(
        Join(FACT, DIM_COUNTRY, "country_code"),
        Join(FACT, DIM_INDICATOR, "indicator"),
        Join(WIDE, DIM_COUNTRY, "country_code"),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "eurostat",
        "european economy",
        "economy of europe",
        "inflation in europe",
        "inflation in the eu",
        "inflation in the euro area",
        "unemployment in europe",
        "unemployment in the eu",
        "eu countries",
        "european countries",
        "monthly inflation",
        "monthly unemployment",
        "youth unemployment",
        "core inflation",
        "energy inflation",
        "food inflation",
        "industrial production",
    ),
    steps=[
        Step("ingest", "Download new editions and append them", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the countries, the figures and the facts",
            build_gold,
            [SILVER],
            [DIM_COUNTRY, DIM_INDICATOR, FACT, WIDE],
        ),
    ],
)
