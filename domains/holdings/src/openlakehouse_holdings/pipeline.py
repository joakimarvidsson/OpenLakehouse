"""Foreign holdings medallion pipeline: the Treasury International Capital (TIC) data of the US Treasury → Bronze →
Silver → Gold (ADR-0146).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_foreign_holdings.holdings_raw``   the three files as delivered, one row for each value, as text
* ``slv_foreign_holdings.observations``   one checked value for each country, month and measure
* ``slv_foreign_holdings.rejects``        rows that were set aside, with the reason
* ``gld_foreign_holdings.dim_country``    location dimension: name, ISO code, region
* ``gld_foreign_holdings.fct_country_month`` what each country holds of the US, and the US of it, by month
* ``gld_foreign_holdings.fct_sector_month``  the same for foreign central banks and for private investors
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
    Headline,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, NestedField, StringType, TimestamptzType

from . import source
from .countries import COUNTRIES, GROUPS, SECTORS, TOTALS
from .rules import COUNTRY_CONTRACT, MONTH_CONTRACT, SECTOR_CONTRACT, SILVER_CONTRACT
from .transforms import CHECKS_SQL, DIM_COUNTRY_SQL, MONTH_SQL, SECTOR_SQL, SILVER_SQL

BRONZE = "brz_foreign_holdings.holdings_raw"
SILVER = "slv_foreign_holdings.observations"
REJECTS = "slv_foreign_holdings.rejects"
DIM_COUNTRY = "gld_foreign_holdings.dim_country"
MONTH = "gld_foreign_holdings.fct_country_month"
SECTOR = "gld_foreign_holdings.fct_sector_month"
SOURCE = "https://home.treasury.gov/data/treasury-international-capital-tic-system"
CREDIT = "Source: US Department of the Treasury, Treasury International Capital"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_CODE: Column = (
    "country_code",
    StringType(),
    "ISO code of three letters, such as JPN. WLD, EMU and EUU are the world, the euro area and the European Union. "
    "Joins to dim_country",
)


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "us_securities, foreign_securities or us_treasuries"),
        *((c, StringType(), "As delivered") for c in source.COLUMNS),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("dataset", StringType(), "us_securities, foreign_securities or us_treasuries"),
        ("tic_code", StringType(), "The Treasury's code of a country, region or kind of holder"),
        ("month_end", DateType(), "Last day of the month"),
        (
            "measure",
            StringType(),
            "The Treasury's name: _pos is a holding, _net what was bought, _valchg a price change",
        ),
        ("value_usd", DoubleType(), "US dollars"),
        ("country", StringType(), "Name as delivered"),
        *_META,
    ],
    key=4,
)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "File"),
        ("country", StringType(), "Country as delivered"),
        ("date", StringType(), "Month as delivered"),
        ("measure", StringType(), "Column of the file"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_HOLDINGS: list[Column] = [
    (
        "treasuries_usd",
        DoubleType(),
        "US government debt that it holds at the end of the month, US dollars. Never add months",
    ),
    ("treasuries_long_usd", DoubleType(), "Of it, bonds and notes: longer than a year"),
    ("treasuries_short_usd", DoubleType(), "Of it, bills: up to a year"),
    (
        "treasuries_bought_usd",
        DoubleType(),
        "US government debt bought minus sold in the month, below zero when it sold more. Months "
        "can be added. Empty before 2023",
    ),
    ("treasuries_share_pct", DoubleType(), "Its part of all US government debt that is held abroad, %"),
    (
        "stocks_usd",
        DoubleType(),
        "American stocks and fund shares that it holds at the end of the month. Never add months",
    ),
    ("stocks_bought_usd", DoubleType(), "American stocks bought minus sold in the month, below zero when it sold more"),
    ("corporate_bonds_usd", DoubleType(), "Bonds of American companies that it holds, longer than a year"),
    ("agency_bonds_usd", DoubleType(), "Bonds of American agencies such as Fannie Mae that it holds"),
]
_NOTE = (
    "Holdings are of the last day of a month: never add them up over months. They are counted where the account is, so "
    "Belgium, Luxembourg, the Cayman Islands and the United Kingdom hold much for others"
)
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_COUNTRY: (
        _schema(
            [
                _CODE,
                ("country_name", StringType(), "Name as the Treasury writes it, such as Korea, South"),
                ("is_group", BooleanType(), "The world, the euro area or the European Union. Leave them out of a sum"),
                ("region", StringType(), "Region of the Treasury, such as Asia or Caribbean. Empty for groups"),
                ("tic_code", StringType(), "The Treasury's code"),
                ("first_month", DateType(), "First month with a value"),
                ("last_month", DateType(), "Newest month with a value"),
            ],
            key=1,
        ),
        f"Countries that hold American securities. Join on country_code. {CREDIT}",
    ),
    MONTH: (
        _schema(
            [
                _CODE,
                ("month_end", DateType(), "Last day of the month"),
                *_HOLDINGS,
                ("treasuries_change_1y_usd", DoubleType(), "US government debt that it holds, now minus a year before"),
                ("stocks_held_by_us_usd", DoubleType(), "The other way round: its stocks that Americans hold"),
                ("government_bonds_held_by_us_usd", DoubleType(), "Its government bonds that Americans hold"),
                ("corporate_bonds_held_by_us_usd", DoubleType(), "Bonds of its companies that Americans hold"),
            ],
            key=2,
        ),
        "What investors of each country hold of the United States, and Americans of that country, by month since 2020. "
        f"{_NOTE}. Join dim_country on country_code. {CREDIT}; shares and changes are calculated here",
    ),
    SECTOR: (
        _schema(
            [
                ("sector", StringType(), "official: central banks and governments. private: everybody else"),
                ("month_end", DateType(), "Last day of the month"),
                *_HOLDINGS,
            ],
            key=2,
        ),
        "What foreign central banks and governments hold of the United States, and what private investors do, by "
        f"month. Never add it up over months. {CREDIT}; shares are calculated here",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_foreign_holdings", {"comment": f"Bronze: holdings as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = {
        r["dataset"]: r["edition"]
        for r in ctx.sql(
            f"SELECT dataset, arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
        ).to_pylist()
    }
    url, new = get_settings().tic_url.rstrip("/"), {}
    with source.client(transport) as http:
        for name in source.FILES:
            digest, rows = source.fetch(http, url, name, wait_s)
            n = rows.num_rows
            if not ctx.quality(BRONZE, f"{name} has rows", n > 0, n, "> 0"):
                raise DataQualityError(f"the file {name} of the Treasury has no rows")
            if known.get(name) != digest:
                rows = rows.append_column("dataset", pa.repeat(name, n))
                new[name] = rows.append_column("edition", pa.repeat(digest, n))
    if not new:
        ctx.log("These editions are loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="these editions are loaded already")
    data = pa.concat_tables(new.values())
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", ctx.run_id), ("_ingested_at", now)):
        data = data.append_column(name, pa.repeat(value, data.num_rows))
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=data.num_rows, rows_out=data.num_rows, message=f"{data.num_rows} rows: {', '.join(new)}")


def _connect() -> duckdb.DuckDBPyConnection:
    """DuckDB with the codes that we know."""
    con = duckdb.connect()
    known = [{"tic_code": t, "country_code": c, "is_group": False, "region": r} for t, (c, r) in COUNTRIES.items()]
    known += [{"tic_code": t, "country_code": c, "name": n, "is_group": True} for t, (c, n) in GROUPS.items()]
    known += [{"tic_code": t, "sector": s} for t, s in SECTORS.items()]
    known += [{"tic_code": t} for t in sorted(TOTALS)]
    fields = [(c, pa.string()) for c in ("tic_code", "country_code", "name", "region", "sector")]
    con.register("known", pa.Table.from_pylist(known, pa.schema([*fields, ("is_group", pa.bool_())])))
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_foreign_holdings", {"comment": f"Silver: checked holdings. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked values. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest editions that were set aside"}
    )
    con = _connect()
    newest = f"SELECT dataset, max(_ingested_at) FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
    con.register(
        "batch",
        ctx.sql(f"SELECT * FROM {_t(BRONZE)} WHERE (dataset, _ingested_at) IN ({newest})"),  # noqa: S608
    )
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT dataset, tic_code, month_end, measure, value_usd, country, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NULL ORDER BY 1, 2, 3, 4"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT dataset, country, date, measure, raw_value AS value, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3, 4"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 5% of the rows set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no values got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    for table, data in ((rejects, bad), (tbl, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_foreign_holdings", {"comment": f"Gold: foreign holdings. {CREDIT}"})
    con = _connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    built = {
        DIM_COUNTRY: con.sql(f"{DIM_COUNTRY_SQL} ORDER BY 1").to_arrow_table(),
        MONTH: con.sql(f"{MONTH_SQL} ORDER BY 1, 2").to_arrow_table(),
        SECTOR: con.sql(f"{SECTOR_SQL} ORDER BY 1, 2").to_arrow_table(),
    }
    ((values,),) = con.execute("SELECT count(*) FROM observations").fetchall()
    ((sums, sums_off, parts, parts_off),) = con.execute(CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(
            MONTH,
            "regions and organisations add up to the world",
            sums > 0 and sums_off <= 0.01 * sums,
            f"{sums_off} of {sums} months do not",
            "at most 1%",
        ),
        ctx.quality(
            MONTH,
            "long and short government debt add up",
            parts > 0 and parts_off <= 0.01 * parts,
            f"{parts_off} of {parts} do not",
            "at most 1%",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the holdings of the countries, their regions and the world do not add up")
    validate(ctx, DIM_COUNTRY, COUNTRY_CONTRACT, built[DIM_COUNTRY])
    validate(ctx, MONTH, MONTH_CONTRACT, built[MONTH])
    validate(ctx, SECTOR, SECTOR_CONTRACT, built[SECTOR])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its country in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    return StepOutcome(
        rows_in=values,
        rows_out=built[MONTH].num_rows + built[SECTOR].num_rows,
        snapshot_id=ctx.catalog.load_table(MONTH).current_snapshot().snapshot_id,
        message=f"{built[DIM_COUNTRY].num_rows} countries and groups, {built[MONTH].num_rows} months",
    )


pipeline = Pipeline(
    name="foreign_holdings_medallion",
    title="Foreign holders of US securities: Bronze → Silver → Gold",
    description="Loads what 80 countries hold of US government debt, American stocks and bonds, and what Americans "
    "hold of theirs, by month since 2020 from the US Treasury, and builds a location dimension of countries, shares "
    "and yearly changes, and central banks next to private investors in Gold.",
    domain="holdings",
    example="Which foreign holders of US government debt sold the most in the last year?",
    refresh=Refresh("50 8 * * 3"),
    headlines=(
        Headline(
            "US government debt held abroad",
            "gld_foreign_holdings.fct_country_month",
            "treasuries_usd",
            "month_end",
            "USD",
            "country_code = 'WLD'",
        ),
        Headline(
            "US government debt held by China",
            "gld_foreign_holdings.fct_country_month",
            "treasuries_usd",
            "month_end",
            "USD",
            "country_code = 'CHN'",
        ),
    ),
    joins=(
        Join(MONTH, DIM_COUNTRY, "country_code"),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "foreign holder",
        "foreign holders of",
        "foreign holding",
        "foreign investor",
        "holders of treasuries",
        "hold us debt",
        "holds us debt",
        "hold american debt",
        "treasuries held",
        "treasury holdings",
        "treasury securities held",
        "american stocks held abroad",
        "capital flows",
        "countries hold",
        "country holds",
        "lends to the united states",
        "owns us debt",
        "own us debt",
        "foreigners",
    ),
    steps=[
        Step("ingest", "Download the three files and append new editions", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the countries, their months and the kinds of holder",
            build_gold,
            [SILVER],
            [DIM_COUNTRY, MONTH, SECTOR],
        ),
    ],
)
