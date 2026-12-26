"""Debt medallion pipeline: what the US government owes, from the US Treasury → Bronze → Silver → Gold (ADR-0127).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_debt.records_raw``         rows of the Treasury's three tables as delivered (append-only)
* ``slv_debt.days``                the debt of each working day
* ``slv_debt.securities``          the debt at the end of a month for each kind of security
* ``slv_debt.rates``               the average interest on each kind of security
* ``slv_debt.rejects``             rows that were set aside, with the reason
* ``gld_debt.dim_security``        every kind of security
* ``gld_debt.fct_debt_day``        the debt by day, with changes
* ``gld_debt.fct_security_month``  the debt by month and security, with its interest; joins on ``security_key``
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import DataQualityError, Param, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.quality import validate
from pyiceberg.expressions import AlwaysTrue
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .rules import DAY_CONTRACT, MONTH_CONTRACT
from .transforms import DAY_FACT_SQL, DAY_SQL, DIM_SQL, MONTH_FACT_SQL, MONTH_SQL, SUM_SQL

BRONZE = "brz_debt.records_raw"
DAYS = "slv_debt.days"
SECURITIES = "slv_debt.securities"
RATES = "slv_debt.rates"
REJECTS = "slv_debt.rejects"
DIM_SECURITY = "gld_debt.dim_security"
FACT_DAY = "gld_debt.fct_debt_day"
FACT_MONTH = "gld_debt.fct_security_month"
SOURCE = "https://fiscaldata.treasury.gov/datasets"
CREDIT = "Source: US Department of the Treasury, Fiscal Data"
WATERMARK = "olh.watermark.bronze_ingested_at"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_AMOUNTS: list[Column] = [
    ("total_usd", DoubleType(), "Debt in US dollars"),
    ("public_usd", DoubleType(), "Owed to others than the government itself, in US dollars"),
    ("government_usd", DoubleType(), "Owed to funds of the government, such as Social Security, in US dollars"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


_SECURITY: list[Column] = [
    ("security_key", StringType(), "Kind of security, such as bills: joins to dim_security"),
    ("month_end", DateType(), "Last day of the month"),
]
_NAMES: list[Column] = [
    ("security", StringType(), "Name of the kind of security"),
    ("is_marketable", BooleanType(), "Whether investors can trade it"),
]
BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "day, month or rate: which of the Treasury's tables"),
        ("record", StringType(), "The row as delivered, as JSON"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
DAYS_SCHEMA = _schema([("record_date", DateType(), "Working day"), *_AMOUNTS, *_META], key=1)
SECURITIES_SCHEMA = _schema([*_SECURITY, *_NAMES, *_AMOUNTS, *_META], key=2)
RATES_SCHEMA = _schema(
    [*_SECURITY, *_NAMES, ("avg_rate_pct", DoubleType(), "Average interest a year, in percent"), *_META], key=2
)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "day, month or rate"),
        ("record", StringType(), "The row as delivered, as JSON"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("security_key", StringType(), "The key that fct_security_month joins to, such as bills"),
        *_NAMES,
        ("kind", StringType(), "How long it runs, or that it is not traded"),
        ("first_month", DateType(), "First loaded month"),
        ("last_month", DateType(), "Last loaded month"),
        ("months", LongType(), "Number of loaded months"),
    ],
    key=1,
)
FACT_DAY_SCHEMA = _schema(
    [
        ("record_date", DateType(), "Working day"),
        ("total_usd", DoubleType(), "What the US government owes, in US dollars"),
        ("public_usd", DoubleType(), "Of this to others than the government itself. None before September 1997"),
        ("government_usd", DoubleType(), "Of this to funds of the government, such as Social Security"),
        ("change_1d_usd", DoubleType(), "Change since the working day before, in US dollars"),
        ("change_1y_usd", DoubleType(), "Change since a year before, in US dollars"),
        ("change_1y_pct", DoubleType(), "Change since a year before, in percent"),
    ],
    key=1,
)
FACT_MONTH_SCHEMA = _schema(
    [
        *_SECURITY,
        *_AMOUNTS,
        ("share_pct", DoubleType(), "Share of the whole debt, in percent"),
        ("avg_rate_pct", DoubleType(), "Average interest a year on this kind, in percent"),
        (
            "interest_a_year_usd",
            DoubleType(),
            "total_usd * avg_rate_pct: a year of interest at this rate, in US dollars",
        ),
        ("change_1y_pct", DoubleType(), "Change of total_usd since a year before, in percent"),
    ],
    key=2,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def this_year() -> int:
    return dt.datetime.now(dt.UTC).year


def check(p: dict[str, Any]) -> None:
    if p.get("from_year") is not None and not source.FIRST_YEAR <= int(p["from_year"]) <= this_year():
        raise ValueError(f"from_year must be from {source.FIRST_YEAR} to {this_year()}")


def first_year(ctx: StepContext) -> int:
    """The year that was asked for. Without one, everything at first, and later the year before the newest day."""
    if ctx.params.get("from_year"):
        return int(ctx.params["from_year"])
    if ctx.catalog.table_exists(DAYS):
        newest = ctx.sql(f"SELECT max(record_date) AS d FROM {_t(DAYS)}")["d"][0].as_py()
        if newest:
            return max(newest.year - 1, source.FIRST_YEAR)
    return source.FIRST_YEAR


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    first = first_year(ctx)
    ensure_namespace(ctx.catalog, "brz_debt", {"comment": f"Bronze: records as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    ctx.log(f"Asking the US Treasury for everything since {first}")
    found = dict(source.fetch(get_settings().debt_url, first))
    # In the first days of a year, nothing of it may be there yet.
    empty = [name for name, rows in found.items() if not rows]
    if not ctx.quality(BRONZE, "each table has rows", not empty, ", ".join(empty) or "all", "all"):
        raise DataQualityError(f"The US Treasury has no rows since {first} in: {', '.join(empty)}")
    rows = [(name, json.dumps(r)) for name, records in found.items() for r in records]
    now = dt.datetime.now(dt.UTC)
    data = pa.table(
        {
            "dataset": [name for name, _ in rows],
            "record": [record for _, record in rows],
            "_source": [SOURCE] * len(rows),
            "_batch_id": [ctx.run_id] * len(rows),
            "_ingested_at": pa.array([now] * len(rows), pa.timestamp("us", tz="UTC")),
        }
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    counts = ", ".join(f"{len(r)} rows by {name}" for name, r in found.items())
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"since {first}: {counts}")


def refine(ctx: StepContext) -> StepOutcome:
    """Check the new rows of Bronze and put them into Silver, in place of rows with the same key."""
    ensure_namespace(ctx.catalog, "slv_debt", {"comment": f"Silver: checked records. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DAYS, DAYS_SCHEMA, "The debt of each working day"),
            (SECURITIES, SECURITIES_SCHEMA, "The debt at the end of each month by kind of security"),
            (RATES, RATES_SCHEMA, "The average interest on each kind of security"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    }
    wm = tables[DAYS].properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("raw", batch)
    con.execute("CREATE TABLE batch AS SELECT * REPLACE (record::JSON AS record) FROM raw")
    con.execute(f"CREATE TABLE days AS {DAY_SQL}")
    con.execute(f"CREATE TABLE months AS {MONTH_SQL}")
    bad = con.sql(
        "SELECT 'day' AS dataset, raw AS record, reason, _batch_id, _ingested_at FROM days WHERE reason IS NOT NULL "
        "UNION ALL SELECT dataset, raw, reason, _batch_id, _ingested_at FROM months WHERE reason IS NOT NULL"
    ).to_arrow_table()
    good = {
        DAYS: con.sql("SELECT * FROM days WHERE reason IS NULL").to_arrow_table(),
        SECURITIES: con.sql("SELECT * FROM months WHERE reason IS NULL AND dataset = 'month'").to_arrow_table(),
        RATES: con.sql("SELECT * FROM months WHERE reason IS NULL AND dataset = 'rate'").to_arrow_table(),
    }
    n = sum(t.num_rows for t in good.values())
    rate = bad.num_rows / max(n + bad.num_rows, 1)
    ok = all(t.num_rows for t in good.values()) and rate < 0.05
    if not ctx.quality(DAYS, "less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {n + bad.num_rows} rows broke a rule: the source may have changed")
    if bad.num_rows:
        tables[REJECTS].append(conform(bad, tables[REJECTS]), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    for ident, data in good.items():
        keys = ["record_date"] if ident == DAYS else ["security_key", "month_end"]
        tbl = tables[ident]
        con.register("new", data)
        con.register("before", ctx.sql(f"SELECT * FROM {_t(ident)}"))
        kept = con.sql(f"SELECT * FROM before ANTI JOIN new USING ({', '.join(keys)})").to_arrow_table()
        tbl.overwrite(
            pa.concat_tables([conform(data, tbl), conform(kept, tbl)]).sort_by([(k, "ascending") for k in keys]),
            overwrite_filter=AlwaysTrue(),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(DAYS), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [DAYS, SECURITIES, RATES, REJECTS])
    newest = pc.max(good[DAYS]["record_date"]).as_py()
    return StepOutcome(
        rows_in=batch.num_rows, rows_out=n, message=f"{n} rows, {bad.num_rows} set aside, newest day {newest}"
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_debt", {"comment": f"Gold: what the US government owes. {CREDIT}"})
    dim, day, month = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DIM_SECURITY, DIM_SCHEMA, "Kinds of securities with which the US government borrows"),
            (FACT_DAY, FACT_DAY_SCHEMA, "The US national debt by day, with changes, calculated"),
            (
                FACT_MONTH,
                FACT_MONTH_SCHEMA,
                "The US national debt by month and kind of security, with interest, calculated. "
                "Join dim_security on security_key",
            ),
        )
    )
    con = duckdb.connect()
    for name, ident in (("days", DAYS), ("amounts", SECURITIES), ("rates", RATES)):
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))
    n = con.execute("SELECT count(*) FROM amounts").fetchall()[0][0]
    securities = con.sql(f"{DIM_SQL} ORDER BY security_key").to_arrow_table()
    by_day = con.sql(f"{DAY_FACT_SQL} ORDER BY record_date").to_arrow_table()
    by_month = con.sql(f"{MONTH_FACT_SQL} ORDER BY month_end, security_key").to_arrow_table()
    off = con.execute(SUM_SQL).fetchall()
    checks = [
        ctx.quality(FACT_MONTH, "one row for each checked amount", by_month.num_rows == n > 0, by_month.num_rows, n),
        ctx.quality(
            FACT_MONTH,
            "the securities add up to the debt of the day",
            not off,
            ", ".join(f"{m}: {a:.0f} and {b:.0f}" for m, a, b in off[:3]) or "all",
            "to 0.1%",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the debt by security and the debt by day do not fit together")
    validate(ctx, FACT_DAY, DAY_CONTRACT, by_day)
    validate(ctx, FACT_MONTH, MONTH_CONTRACT, by_month)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its security in between.
    for tbl, data in ((dim, securities), (month, by_month), (day, by_day)):
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([DAYS, SECURITIES, RATES], [DIM_SECURITY, FACT_DAY, FACT_MONTH])
    return StepOutcome(
        rows_in=n,
        rows_out=by_day.num_rows + by_month.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT_DAY).current_snapshot().snapshot_id,
        message=f"{by_day.num_rows} days, {securities.num_rows} kinds of securities",
    )


pipeline = Pipeline(
    name="debt_medallion",
    title="US national debt: Bronze → Silver → Gold",
    description="Loads what the US government owes from the US Treasury, for each working day since 1993 and by "
    "kind of security since 2001, and builds a dimension of securities, the debt with its changes, and its "
    "interest in Gold.",
    domain="debt",
    example="How much did the US national debt grow in the last year?",
    refresh=Refresh("0 22 * * 1-5", params={"from_year": None}),
    topics=(
        "national debt",
        "government debt",
        "public debt",
        "federal debt",
        "us debt",
        "debt of the us",
        "interest on the debt",
    ),
    params=[
        Param(
            "from_year",
            "integer",
            None,
            "First year to load, from 1993. Empty: everything on the first run, later the last two years",
        ),
    ],
    steps=[
        Step("ingest", "Download the three tables and append them", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each row, set bad ones aside", refine, [BRONZE], [DAYS, SECURITIES, RATES, REJECTS]),
        Step(
            "build_gold",
            "Build the securities, the debt by day and by month",
            build_gold,
            [DAYS, SECURITIES, RATES],
            [DIM_SECURITY, FACT_DAY, FACT_MONTH],
        ),
    ],
    validate=check,
)
