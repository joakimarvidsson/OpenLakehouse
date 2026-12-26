"""Economies medallion pipeline: large economies by month and quarter, and what the OECD expects for them → Bronze →
Silver → Gold (ADR-0159).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_economies.observations_raw``   every number as the OECD delivers it, as text
* ``slv_economies.observations``       one number for each economy, series and period
* ``gld_economies.dim_economy``        location dimension: countries and groups, with their region
* ``gld_economies.fct_economy_month``, ``fct_economy_quarter``, ``fct_outlook_year`` and ``fct_newest``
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
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import source
from .names import GROUPS, MONTH, QUARTER, REGIONS, RENAMED
from .rules import MONTH_CONTRACT, NEWEST_CONTRACT, OUTLOOK_CONTRACT, QUARTER_CONTRACT
from .transforms import MONTH_SQL, NEWEST_SQL, OUTLOOK_SQL, QUARTER_SQL, SILVER_SQL

BRONZE = "brz_economies.observations_raw"
SILVER = "slv_economies.observations"
DIM = "gld_economies.dim_economy"
BY_MONTH = "gld_economies.fct_economy_month"
BY_QUARTER = "gld_economies.fct_economy_quarter"
OUTLOOK = "gld_economies.fct_outlook_year"
NEWEST = "gld_economies.fct_newest"
SOURCE = "https://data-explorer.oecd.org"
CREDIT = "Source: OECD, Key short-term economic indicators and Economic Outlook, https://data-explorer.oecd.org"
FIRST_YEAR = 1960
ENOUGH = 40  # countries, of 51
ENOUGH_PRICES = 25  # in the newer table of prices. The older one has the rest

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_ECONOMY: Column = ("economy_code", StringType(), "Country (ISO, three letters) or group: joins to dim_economy")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "month, quarter, prices, prices_before or outlook"),
        ("source_table", StringType(), "Table of the OECD with its version"),
        ("economy", StringType(), "Code of the OECD"),
        ("economy_name", StringType(), "Name of the OECD"),
        ("series", StringType(), "Measure, unit and change, such as SHARE.GR.GY"),
        ("period", StringType(), "2026-11, 2026-Q3 or 2028"),
        ("value", StringType(), "As delivered"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("dataset", StringType(), "month, quarter or outlook"),
        ("economy_code", StringType(), "Country (ISO, three letters) or group"),
        ("series", StringType(), "Measure, unit and change, such as SHARE.GR.GY"),
        ("period_end", DateType(), "Last day of the month, quarter or year"),
        ("value", DoubleType(), "The number, in the unit of the OECD"),
    ],
    key=4,
)
_FALLS = "Below zero: less than before"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM: (
        _schema(
            [
                (
                    "economy_code",
                    StringType(),
                    "ISO code of three letters, such as DEU. Groups: EURO, EU, G7, G20, OECD, W",
                ),
                ("economy", StringType(), "Name, such as Germany or Euro area"),
                ("kind", StringType(), "country or group. Leave groups out when you rank countries"),
                ("region", StringType(), "Part of the world, such as Europe or Asia"),
            ],
            key=1,
        ),
        "51 countries with large economies, and groups such as the euro area and the G7",
    ),
    BY_MONTH: (
        _schema(
            [
                _ECONOMY,
                ("month_end", DateType(), "Last day of the month"),
                ("unemployment_pct", DoubleType(), "Unemployed, % of the labour force, without the seasons"),
                (
                    "inflation_pct",
                    DoubleType(),
                    "Consumer prices compared with a year before, %. Below zero: they fell",
                ),
                ("core_inflation_pct", DoubleType(), "The same without food and energy, %"),
                ("long_rate_pct", DoubleType(), "Interest rate of the government for ten years, %"),
                ("short_rate_pct", DoubleType(), "Interest rate among banks for three months, %"),
                ("share_prices_change_1y_pct", DoubleType(), f"Share prices compared with a year before, %. {_FALLS}"),
                (
                    "production_change_1y_pct",
                    DoubleType(),
                    f"What factories make, compared with a year before, %. {_FALLS}",
                ),
                (
                    "retail_change_1y_pct",
                    DoubleType(),
                    f"What shops sell, without price rises, change in a year, %. {_FALLS}",
                ),
                ("wages_change_1y_pct", DoubleType(), f"Hourly pay in manufacturing, change in a year, %. {_FALLS}"),
                ("exports_usd", DoubleType(), "Goods sold abroad in the month, US dollars"),
                ("imports_usd", DoubleType(), "Goods bought abroad in the month, US dollars"),
                ("trade_balance_usd", DoubleType(), "Exports minus imports, US dollars. Below zero: more was bought"),
                ("units_per_usd", DoubleType(), "National currency for one US dollar, average of the month"),
                (
                    "consumer_confidence",
                    DoubleType(),
                    "Survey of households. Compare with the past of the same country only",
                ),
                (
                    "business_confidence",
                    DoubleType(),
                    "Survey of factories. Compare with the past of the same country only",
                ),
                (
                    "leading_indicator",
                    DoubleType(),
                    "100 is the long-term trend. Above and rising: the economy speeds up",
                ),
            ],
            key=2,
        ),
        "Large economies by month since 2000: unemployment, inflation, interest rates, share prices, production, trade "
        "and confidence. The newest months are not complete, and a column is empty until a country publishes it: for "
        "the newest number of each country use fct_newest. Join dim_economy on economy_code",
    ),
    BY_QUARTER: (
        _schema(
            [
                _ECONOMY,
                ("quarter_end", DateType(), "Last day of the quarter"),
                (
                    "gdp_growth_pct",
                    DoubleType(),
                    "Economic output compared with the quarter before, real, %. Below zero: it shrank",
                ),
                (
                    "gdp_change_1y_pct",
                    DoubleType(),
                    "Economic output compared with a year before, real, %. Below zero: it shrank",
                ),
                (
                    "consumption_change_1y_pct",
                    DoubleType(),
                    f"Spending of households, change in a year, real, %. {_FALLS}",
                ),
                ("investment_change_1y_pct", DoubleType(), f"Investment, change in a year, real, %. {_FALLS}"),
                (
                    "unit_labour_cost_change_1y_pct",
                    DoubleType(),
                    f"Pay for the same output, change in a year, %. {_FALLS}",
                ),
                ("current_account_pct_gdp", DoubleType(), "Current account, % of GDP. Below zero: borrows from abroad"),
            ],
            key=2,
        ),
        "Economic growth (GDP) of large economies by quarter since 2000, with consumption, investment, labour cost "
        "and the current account. Join dim_economy on economy_code",
    ),
    OUTLOOK: (
        _schema(
            [
                _ECONOMY,
                ("year", IntegerType(), "Calendar year"),
                ("gdp_growth_pct", DoubleType(), "Growth of the economy, real, %. Below zero: it shrinks"),
                ("inflation_pct", DoubleType(), "Consumer prices compared with the year before, %"),
                ("core_inflation_pct", DoubleType(), "The same without food and energy, %"),
                ("unemployment_pct", DoubleType(), "Unemployed, % of the labour force"),
                ("budget_balance_pct_gdp", DoubleType(), "Balance of the state, % of GDP. Below zero: a deficit"),
                ("public_debt_pct_gdp", DoubleType(), "Debt of the state, % of GDP"),
                ("current_account_pct_gdp", DoubleType(), "Current account, % of GDP. Below zero: borrows from abroad"),
                ("short_rate_pct", DoubleType(), "Interest rate for three months, %"),
                ("long_rate_pct", DoubleType(), "Interest rate for ten years, %"),
                ("is_forecast", BooleanType(), "True: the year is not over, or not counted yet. The OECD expects it"),
                ("edition", StringType(), "Version of the OECD's table that it comes from"),
            ],
            key=2,
        ),
        "What the OECD expects: growth, inflation, unemployment, budget and debt of large economies by year, "
        "with forecasts for about two years, from its newest Economic Outlook. Filter is_forecast for what comes. "
        "Join dim_economy on economy_code",
    ),
    NEWEST: (
        _schema(
            [
                _ECONOMY,
                ("indicator", StringType(), "Such as Unemployment rate, Inflation or Economic growth in a year"),
                ("value", DoubleType(), "The newest number"),
                ("unit", StringType(), "Unit of the value"),
                ("period_end", DateType(), "Last day of the month or quarter that it is about"),
            ],
            key=2,
        ),
        "The newest number of each indicator and country, whatever month it is about: use it for how things are now. "
        "Always filter one indicator. Join dim_economy on economy_code",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def check(p: dict[str, Any]) -> None:
    last = dt.datetime.now(dt.UTC).year - 1
    if not FIRST_YEAR <= int(p["start_year"]) <= last:
        raise ValueError(f"start_year must be from {FIRST_YEAR} to {last}")


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    """The OECD delivers and corrects all years at once, so the newest answer replaces the one before. Earlier ones stay
    in the history of the table."""
    ensure_namespace(ctx.catalog, "brz_economies", {"comment": f"Bronze: numbers as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    answers = source.ask(int(ctx.params["start_year"]), get_settings().economies_url)
    rows: list[source.Observation] = []
    for name, found in answers.items():
        ctx.log(f"{name}: {len(found)} numbers")
        countries = len({o.economy for o in found} & REGIONS.keys())
        least = ENOUGH_PRICES if name == "prices" else ENOUGH
        if not ctx.quality(BRONZE, f"{name}: most countries are there", countries >= least, countries, f">= {least}"):
            raise DataQualityError(f"the OECD delivers only {countries} countries by {name}")
        rows += found
    n = len(rows)
    data = pa.table(
        {
            "dataset": [o.dataset for o in rows],
            "source_table": [o.table for o in rows],
            "economy": [o.economy for o in rows],
            "economy_name": [o.economy_name for o in rows],
            "series": [o.series for o in rows],
            "period": [o.period for o in rows],
            "value": [o.value for o in rows],
            "_source": [SOURCE] * n,
            "_batch_id": [ctx.run_id] * n,
            "_ingested_at": pa.array([dt.datetime.now(dt.UTC)] * n, pa.timestamp("us", tz="UTC")),
        }
    )
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} numbers")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_economies", {"comment": f"Silver: one number a period. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked numbers. {CREDIT}"})
    raw = ctx.sql(f"SELECT dataset, economy, series, period, value FROM {_t(BRONZE)}")
    con = duckdb.connect()
    con.register("raw", raw)
    data = con.sql(SILVER_SQL).to_arrow_table()
    con.register("v", data)
    delivered = {(r[0], r[1]) for r in con.execute("SELECT DISTINCT dataset, series FROM v").fetchall()}
    wanted = {("month", s) for _, s, *_ in MONTH} | {("quarter", s) for _, s, *_ in QUARTER}
    missing = sorted(s for _, s in wanted - delivered)
    if not ctx.quality(SILVER, "every indicator is delivered", not missing, ", ".join(missing) or "all", "all"):
        raise DataQualityError(f"the OECD no longer delivers {', '.join(missing)}")
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER])
    return StepOutcome(rows_in=raw.num_rows, rows_out=data.num_rows, message=f"{data.num_rows} numbers")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_economies", {"comment": f"Gold: large economies. {CREDIT}"})
    con = duckdb.connect()
    silver = ctx.sql(f"SELECT * FROM {_t(SILVER)}")
    con.register("v", silver)
    con.register(
        "indicators",
        pa.Table.from_pylist(
            [
                {"dataset": d, "series": s, "factor": float(f), "unit": u, "indicator": n}
                for d, columns in (("month", MONTH), ("quarter", QUARTER))
                for _, s, f, u, n in columns
            ]
        ),
    )
    names = {
        r["economy"]: r["economy_name"]
        for r in ctx.sql(f"SELECT DISTINCT economy, economy_name FROM {_t(BRONZE)}").to_pylist()
    }
    outlook_tables = ctx.sql(f"SELECT max(source_table) AS t FROM {_t(BRONZE)} WHERE dataset = 'outlook'")
    edition = outlook_tables.to_pylist()[0]["t"]
    economies = [
        {"economy_code": c, "economy": RENAMED.get(names[c], names[c]), "kind": "country", "region": r}
        for c, r in REGIONS.items()
        if c in names
    ] + [{"economy_code": c, "economy": n, "kind": "group", "region": r} for c, (n, r) in GROUPS.items()]
    outlook = con.sql(OUTLOOK_SQL, params={"today": dt.datetime.now(dt.UTC).date()}).to_arrow_table()
    built = {
        DIM: pa.Table.from_pylist(sorted(economies, key=lambda e: str(e["economy_code"]))),
        BY_MONTH: con.sql(MONTH_SQL).to_arrow_table(),
        BY_QUARTER: con.sql(QUARTER_SQL).to_arrow_table(),
        OUTLOOK: outlook.append_column("edition", pa.array([edition] * outlook.num_rows, pa.string())),
        NEWEST: con.sql(NEWEST_SQL).to_arrow_table(),
    }
    for ident, contract in (
        (BY_MONTH, MONTH_CONTRACT),
        (BY_QUARTER, QUARTER_CONTRACT),
        (OUTLOOK, OUTLOOK_CONTRACT),
        (NEWEST, NEWEST_CONTRACT),
    ):
        validate(ctx, ident, contract, built[ident])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    ((month, quarter, year),) = con.execute(
        "SELECT max(period_end) FILTER (dataset = 'month'), max(period_end) FILTER (dataset = 'quarter'), "
        "max(year(period_end)) FROM v"
    ).fetchall()
    return StepOutcome(
        rows_in=silver.num_rows,
        rows_out=sum(t.num_rows for name, t in built.items() if ".fct_" in name),
        snapshot_id=ctx.catalog.load_table(BY_MONTH).current_snapshot().snapshot_id,
        message=f"{len(economies)} economies, months up to {month}, quarters up to {quarter}, forecasts up to {year}",
    )


pipeline = Pipeline(
    name="economies_medallion",
    title="Large economies and their forecasts: Bronze → Silver → Gold",
    description="Loads unemployment, inflation, interest rates, share prices, production, trade and confidence of 51 "
    "countries by month, their growth by quarter, and the forecasts of the newest OECD Economic Outlook. Builds a "
    "location dimension of countries and groups, facts by month, quarter and year, and the newest number of each.",
    domain="economies",
    example="Which countries does the OECD expect to grow the most next year?",
    refresh=Refresh("50 11 * * 1-5"),
    headlines=(
        Headline(
            "Inflation in the USA",
            "gld_economies.fct_economy_month",
            "inflation_pct",
            "month_end",
            "%",
            "economy_code = 'USA'",
        ),
        Headline(
            "Inflation in the euro area",
            "gld_economies.fct_economy_month",
            "inflation_pct",
            "month_end",
            "%",
            "economy_code = 'EURO'",
        ),
        Headline(
            "Inflation in Japan",
            "gld_economies.fct_economy_month",
            "inflation_pct",
            "month_end",
            "%",
            "economy_code = 'JPN'",
        ),
        Headline(
            "Unemployment in the USA",
            "gld_economies.fct_economy_month",
            "unemployment_pct",
            "month_end",
            "%",
            "economy_code = 'USA'",
        ),
        Headline(
            "Unemployment in the euro area",
            "gld_economies.fct_economy_month",
            "unemployment_pct",
            "month_end",
            "%",
            "economy_code = 'EURO'",
        ),
        Headline(
            "Economic growth in the USA, in a year",
            "gld_economies.fct_economy_quarter",
            "gdp_change_1y_pct",
            "quarter_end",
            "%",
            "economy_code = 'USA'",
        ),
        Headline(
            "Economic growth in Germany, in a year",
            "gld_economies.fct_economy_quarter",
            "gdp_change_1y_pct",
            "quarter_end",
            "%",
            "economy_code = 'DEU'",
        ),
    ),
    joins=(
        Join(BY_MONTH, DIM, "economy_code"),
        Join(BY_QUARTER, DIM, "economy_code"),
        Join(OUTLOOK, DIM, "economy_code"),
        Join(NEWEST, DIM, "economy_code"),
        Join(DIM, "gld_countries.dim_country", "economy_code", "country_code"),
    ),
    topics=(
        "economic forecast",
        "economic outlook",
        "growth forecast",
        "inflation forecast",
        "oecd",
        "consumer confidence",
        "business confidence",
        "leading indicator",
        "industrial production",
        "retail trade",
        "gdp by quarter",
        "quarterly gdp",
    ),
    params=[Param("start_year", "integer", 2000, "First year to load, from 1960")],
    steps=[
        Step("ingest", "Ask for months, quarters and forecasts", ingest, [SOURCE], [BRONZE]),
        Step("refine", "One number for each economy, indicator and period", refine, [BRONZE], [SILVER]),
        Step("build_gold", "Build economies, months, quarters and forecasts", build_gold, [SILVER], list(GOLD)),
    ],
    validate=check,
)
