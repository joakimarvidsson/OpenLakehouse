"""What the pipelines of contracts and of grants share: the steps from USAspending.gov to Gold, and the columns that
both have. Each of them says in a ``Spending`` what it asks for, and which tables it builds."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Param,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import transforms as sql
from .rules import PLACE_CONTRACT, SILVER_CONTRACT, fact
from .source import FIRST_YEAR, Kind, Row, Site, fiscal_year

SOURCE = "https://api.usaspending.gov"
CREDIT = "Source: USAspending.gov, US Department of the Treasury"
PARAMS = [
    Param("years", "integer", 10, "How many fiscal years to load, up to the last one"),
    Param("end_year", "integer", None, "Last fiscal year to load. Empty: the current one"),
]

Column = tuple[str, Any, str]
META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
YEAR: Column = (
    "fiscal_year",
    IntegerType(),
    "Fiscal year of the US government: 2025 is October 2024 to September 2025",
)
AMOUNT: Column = (
    "amount_usd",
    DoubleType(),
    "US dollars that were promised in the year, not yet paid. Below zero when more was cancelled than promised",
)
COMPLETE: Column = (
    "is_complete",
    BooleanType(),
    "Whether all is published: 90 days after the end, and later if a large agency is still missing",
)
FIGURES: list[Column] = [
    YEAR,
    AMOUNT,
    ("share_pct", DoubleType(), "Its part of the whole year, %"),
]
CHANGE: list[Column] = [
    ("change_1y_pct", DoubleType(), "Change to the year before, %. Below zero: less. Empty until the year is complete"),
    COMPLETE,
]
SEEN: list[Column] = [
    ("first_year", IntegerType(), "First fiscal year with a value"),
    ("last_year", IntegerType(), "Newest fiscal year with a value"),
]


def schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


@dataclass(frozen=True)
class Spending:
    """Contracts or grants: what is asked for, and the tables that Gold has of them."""

    name: str
    kind: Kind
    gold: dict[str, tuple[Schema, str]]
    # The query of each Gold table, dimensions first, with its parameters. ``loaded`` is the day of the newest answer.
    queries: Callable[[duckdb.DuckDBPyConnection, dt.date], dict[str, tuple[str, dict[str, Any]]]]

    @property
    def bronze(self) -> str:
        return f"brz_{self.name}.sums_raw"

    @property
    def silver(self) -> str:
        return f"slv_{self.name}.observations"

    @property
    def rejects(self) -> str:
        return f"slv_{self.name}.rejects"

    @property
    def every_year(self) -> set[str]:
        """The kinds of rows that every year has to have."""
        return {"month", "state", *self.kind.programs, *self.kind.lists} - {self.kind.registered}

    @property
    def dataset_column(self) -> Column:
        return ("dataset", StringType(), f"One of: {', '.join(sorted(self.every_year | {self.kind.registered}))}")

    def table(self, name: str) -> str:
        return f"gld_{self.name}.{name}"

    def steps(self, build: str) -> list[Step]:
        return [
            Step(
                "ingest",
                "Ask for the sums of each fiscal year and append them",
                partial(ingest, self),
                [SOURCE],
                [self.bronze],
            ),
            Step(
                "refine",
                "Check each sum, set bad ones aside",
                partial(refine, self),
                [self.bronze],
                [self.silver, self.rejects],
            ),
            Step("build_gold", build, partial(build_gold, self), [self.silver], list(self.gold)),
        ]


def bronze_schema(s: Spending) -> Schema:
    return schema(
        [
            s.dataset_column,
            ("fiscal_year", StringType(), "Fiscal year that was asked for"),
            *((c, StringType(), "As delivered") for c in ("code", "name", "amount", "population")),
            *META,
        ]
    )


def silver_schema(s: Spending) -> Schema:
    return schema(
        [
            s.dataset_column,
            YEAR,
            ("code", StringType(), "Code of what the row is about, or month of the fiscal year"),
            ("name", StringType(), "Name as delivered"),
            AMOUNT,
            ("population", LongType(), "People at the census of 2020, for states"),
            *META,
        ]
    )


def rejects_schema(s: Spending) -> Schema:
    return schema(
        [
            s.dataset_column,
            YEAR,
            ("code", StringType(), "Code as delivered"),
            ("name", StringType(), "Name as delivered"),
            ("amount", StringType(), "Amount as delivered"),
            ("reason", StringType(), "Why it was set aside"),
            *META,
        ]
    )


def joined(name: str, dim: str) -> Column:
    return (name, StringType(), f"Joins to {dim.split('.')[1]}")


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def years(p: dict[str, Any], today: dt.date | None = None) -> range:
    now = fiscal_year(today or dt.datetime.now(dt.UTC).date())
    last = int(p["end_year"] or now)
    if not 1 <= int(p["years"]) <= 30:
        raise ValueError("years must be from 1 to 30")
    if not FIRST_YEAR <= last <= now:
        raise ValueError(f"end_year must be from {FIRST_YEAR} to {now}")
    return range(max(last - int(p["years"]) + 1, FIRST_YEAR), last + 1)


def ingest(s: Spending, ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, f"brz_{s.name}", {"comment": f"Bronze: {s.name} as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, s.bronze, bronze_schema(s), properties={"comment": f"As delivered. {CREDIT}"})
    rows: list[Row] = []
    asked = years(ctx.params)
    with Site(get_settings().usaspending_url, s.kind, transport, wait_s) as site:
        for year in asked:
            new = [{**r, "fiscal_year": str(year)} for r in site.year(year)]
            missing = sorted(s.every_year - {str(r["dataset"]) for r in new})
            # A year that has just begun has nothing at first, or only months of zero.
            begun = year == asked[-1] and all(r["dataset"] == "month" and not float(r["amount"] or 0) for r in new)
            if begun:
                new = []
            if not ctx.quality(
                s.bronze, f"{year} has every kind of sum", begun or not missing, missing or "all", "all"
            ):
                raise DataQualityError(f"USAspending.gov has nothing by {', '.join(missing)} for {year}")
            rows += new
            ctx.log(f"{len(new)} sums of the fiscal year {year}")
    if not ctx.quality(s.bronze, f"the source has {s.name}", bool(rows), len(rows), "> 0"):
        raise DataQualityError(f"USAspending.gov has no {s.name} for these years")
    names = [f.name for f in bronze_schema(s).fields if not f.name.startswith("_")]
    data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", ctx.run_id), ("_ingested_at", now)):
        data = data.append_column(name, pa.repeat(value, data.num_rows))
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [s.bronze])
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"{len(rows)} sums of {len(asked)} years")


def refine(s: Spending, ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, f"slv_{s.name}", {"comment": f"Silver: checked {s.name}. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, s.silver, silver_schema(s), properties={"comment": f"Checked sums. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog,
        s.rejects,
        rejects_schema(s),
        properties={"comment": "Rows of the newest answers that were set aside"},
    )
    con = duckdb.connect()
    con.register("batch", ctx.sql(f"SELECT * FROM {_t(s.bronze)}"))  # noqa: S608
    con.execute(f"CREATE TABLE sorted AS {sql.SILVER_SQL}")
    good = con.sql(
        "SELECT * EXCLUDE (reason, raw_amount) FROM sorted WHERE reason IS NULL ORDER BY dataset, fiscal_year, code"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT dataset, fiscal_year, code, name, raw_amount AS amount, reason, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    if not ctx.quality(
        s.silver, "less than 5% of the rows set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"
    ):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule, so the source may have changed")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {s.rejects}", "WARN")
    validate(ctx, s.silver, SILVER_CONTRACT, good)
    for table, data in ((rejects, bad), (tbl, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([s.bronze], [s.silver, s.rejects])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} sums, {bad.num_rows} set aside")


def build_gold(s: Spending, ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, f"gld_{s.name}", {"comment": f"Gold: US government {s.name}. {CREDIT}"})
    con = duckdb.connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(s.silver)}"))  # noqa: S608
    con.create_function("written", sql.written, ["VARCHAR"], "VARCHAR")
    con.execute(sql.SUMS_SQL)
    for year, agencies in con.execute("SELECT * FROM late ORDER BY 1").fetchall():
        ctx.quality(
            s.table("fct_agency_year"), f"{year} has all large agencies", False, f"without {agencies}", warn_only=True
        )
        ctx.log(f"{year} is not complete: {agencies} published nearly nothing for it", "WARN")
    ((n, agencies_off, places_off),) = con.execute(sql.CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(
            s.table("fct_agency_year"),
            f"agencies add up to all {s.name}",
            n > 0 and not agencies_off,
            agencies_off,
            f"0 of {n}",
        ),
        ctx.quality(
            s.table("fct_place_year"),
            f"states and countries add up to all {s.name}",
            n > 0 and not places_off,
            places_off,
            "0",
        ),
    ]
    for part, code in s.kind.programs.items():
        ((off,),) = con.execute(sql.PROGRAM_CHECK_SQL, {"part": part, "code": code}).fetchall()
        name = f"{part} of the states adds up to the programme"
        checks.append(ctx.quality(s.table("fct_place_year"), name, not off, off, "0"))
    if not all(checks):
        raise DataQualityError("the sums by month, agency and place do not fit together")
    ((loaded,),) = con.execute("SELECT CAST(max(timezone('UTC', _ingested_at)) AS DATE) FROM observations").fetchall()
    queries = s.queries(con, loaded)
    built = {ident: con.execute(query, params).to_arrow_table() for ident, (query, params) in queries.items()}
    places, facts = s.table("dim_place"), [ident for ident in s.gold if ".fct_" in ident]
    validate(ctx, places, PLACE_CONTRACT, built[places])
    for ident in facts:
        validate(ctx, ident, fact(s.gold[ident][0].fields[0].name), built[ident])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without its place or company in between.
    for ident, data in built.items():
        schema, comment = s.gold[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([s.silver], list(built))
    return StepOutcome(
        rows_in=con.execute("SELECT count(*) FROM observations").fetchall()[0][0],
        rows_out=sum(built[t].num_rows for t in facts),
        snapshot_id=ctx.catalog.load_table(s.table("fct_place_year")).current_snapshot().snapshot_id,
        message=f"{n} fiscal years, {built[places].num_rows} places, {sum(built[t].num_rows for t in facts)} figures",
    )
