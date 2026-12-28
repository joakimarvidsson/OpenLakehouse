"""Every application for a mortgage in the United States since 2018, counted: the HMDA data of the Consumer Financial
Protection Bureau → Bronze → Silver → Gold (ADR-0257).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_mortgages.{counts,lenders}_raw``     numbers as the service gives them
* ``slv_mortgages.counts``                   with names, checked: six ways to divide a year have the same total
* ``gld_mortgages.fct_year``                 the country, one row for each year
* ``gld_mortgages.fct_state_year``           each state
* ``gld_mortgages.fct_group_year``           by purpose, kind of loan and home, race, ethnicity and sex
* ``gld_mortgages.fct_state_group_year``     the same in each state
* ``gld_mortgages.dim_lender``               every lender that reports
* ``gld_mortgages.fct_lender_year``          the 100 largest lenders of each year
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
from openlakehouse.pipelines.download import client
from openlakehouse.quality import validate
from pyiceberg.expressions import EqualTo
from pyiceberg.schema import Schema
from pyiceberg.types import DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import rules, source
from . import transforms as sql
from .names import BY_PURPOSE, SPLITS, STATES

COUNTS_RAW, LENDERS_RAW = "brz_mortgages.counts_raw", "brz_mortgages.lenders_raw"
COUNTS = "slv_mortgages.counts"
G = "gld_mortgages"
YEAR, STATE, GROUP = f"{G}.fct_year", f"{G}.fct_state_year", f"{G}.fct_group_year"
STATE_GROUP, DIM_LENDER, LENDER = f"{G}.fct_state_group_year", f"{G}.dim_lender", f"{G}.fct_lender_year"
DIM_STATE = "gld_us_banks.dim_state"
SOURCE = "https://ffiec.cfpb.gov/data-browser/"
CREDIT = (
    "Source: HMDA data (Home Mortgage Disclosure Act) of the US Consumer Financial Protection Bureau and the FFIEC, "
    "published by the US government. Counted and calculated here"
)

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM = StringType(), IntegerType(), LongType(), DoubleType()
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


COUNTS_RAW_SCHEMA = _schema(
    [
        ("year", _INT, "Year of the decision"),
        ("state", _TEXT, "State. Empty: the whole country"),
        ("lei", _TEXT, "Lender. Empty: all"),
        ("split", _TEXT, "What the year is divided by, as the service names it"),
        ("part", _TEXT, "Part of it"),
        ("action", _TEXT, "What the lender did, 1 to 8"),
        ("loans", _LONG, "Records"),
        ("amount", _NUM, "Sum of the amounts, US dollars"),
        *_META,
    ]
)
LENDERS_RAW_SCHEMA = _schema(
    [
        ("year", _INT, "Year"),
        ("lei", _TEXT, "Legal Entity Identifier"),
        ("name", _TEXT, "Name in that year"),
        ("records", _LONG, "Records that it reported"),
        *_META,
    ]
)
COUNTS_SCHEMA = _schema(
    [
        ("year", _INT, "Year of the decision"),
        ("place", _TEXT, "State, or US"),
        ("lei", _TEXT, "Lender. Empty text: all of them"),
        ("split", _TEXT, "What the year is divided by"),
        ("part", _TEXT, "Part of it"),
        (
            "action",
            _INT,
            "1 loan made, 2 approved and not taken, 3 denied, 4 withdrawn, 5 incomplete, 6 loan bought from "
            "another lender, 7 and 8 no and yes to a request before a home was found",
        ),
        ("position", _INT, "Order of the parts"),
        ("loans", _LONG, "Records"),
        ("amount_usd", _NUM, "Sum of the amounts. Sums of denied ones have typing errors of lenders"),
        *_META,
    ],
    key=6,
)

_YEAR: Column = ("year", _INT, "Year of the decision")
_STATE: Column = ("state_code", _TEXT, "State such as TX, DC or PR. Joins to dim_state")
_STATE_NAME: Column = ("state_name", _TEXT, "Name of the state")
_LEI: Column = ("lei", _TEXT, "Legal Entity Identifier of the lender. Joins to dim_lender")
_LENDER: Column = ("lender", _TEXT, "Name, newest one")
_DIVIDED: Column = ("divided_by", _TEXT, f"Always filter by one of: {', '.join(s.name for s in SPLITS.values())}")
_GROUP: Column = ("group_name", _TEXT, "Group, such as Buying a home, FHA (Federal Housing Administration) or Asian")
_FIGURES: list[Column] = [
    ("applications", _LONG, "Applications, also withdrawn and incomplete ones"),
    ("decided", _LONG, "Applications that the lender decided: loans, denied, and approved but not taken"),
    ("loans", _LONG, "Mortgages that were made"),
    ("denied", _LONG, "Applications that the lender refused"),
    ("denied_pct", _NUM, "How often lenders say no: denied, % of the decided applications"),
]
_LENT: list[Column] = [
    ("lent_usd", _NUM, "Sum of the mortgages that were made, US dollars"),
    ("mean_loan_usd", _NUM, "Mean mortgage, US dollars"),
]
_BY_PURPOSE: list[Column] = [
    ("purchase_loans", _LONG, "Mortgages to buy a home"),
    ("mean_purchase_loan_usd", _NUM, "Mean mortgage to buy a home, US dollars. Some are for whole buildings"),
    ("purchase_denied_pct", _NUM, "Denied to people who want to buy a home, % of the decided"),
    ("refinance_loans", _LONG, "Mortgages that replace an older one"),
    ("improvement_loans", _LONG, "Mortgages to improve a home"),
]
_CHANGES: list[Column] = [
    ("loans_change_1y_pct", _NUM, "Mortgages that were made against the year before, %"),
    ("purchase_change_1y_pct", _NUM, "Mortgages to buy a home against the year before, %"),
    ("denied_change_1y_points", _NUM, "denied_pct against the year before, percentage points"),
]
_GROUP_FIGURES: list[Column] = [
    *_FIGURES,
    _CHANGES[2],
    ("share_pct", _NUM, "Part of all mortgages that were made, %"),
    *_LENT,
]
FAIR = (
    "The figures do not know the income, debts and credit score of the applicants, so a difference between groups does "
    "not say why"
)
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            YEAR,
            [_YEAR, *_FIGURES, *_LENT, *_BY_PURPOSE, *_CHANGES],
            1,
            "Mortgages in the United States by year since 2018: applications, loans to buy a home or refinance, and "
            "how often lenders say no",
            rules.YEAR,
        ),
        (
            STATE,
            [
                _STATE,
                _YEAR,
                _STATE_NAME,
                *_FIGURES,
                *_LENT,
                *_BY_PURPOSE,
                *_CHANGES,
                ("denied_rank", _INT, "1 is the state where lenders say no most often in that year"),
                (
                    "purchase_loan_rank",
                    _INT,
                    "1 is the state with the largest mean mortgage to buy a home in that year",
                ),
            ],
            2,
            "Mortgages in each US state by year since 2018. For where lenders refuse most, or where mortgages are the "
            "largest, start here with the newest year",
            rules.STATE,
        ),
        (
            GROUP,
            [_YEAR, _DIVIDED, _GROUP, *_GROUP_FIGURES],
            3,
            "Mortgages in the United States by year, divided by purpose, kind of loan (FHA, VA), kind of home, race, "
            f"ethnicity or sex of the applicants. Each of them adds up to all, so never add two of them. {FAIR}",
            rules.GROUP,
        ),
        (
            STATE_GROUP,
            [_STATE, _YEAR, _DIVIDED, _GROUP, _STATE_NAME, *_GROUP_FIGURES],
            4,
            "The same in each US state: mortgages by year, purpose, kind of loan and home, race, ethnicity and sex. "
            f"{FAIR}",
            rules.STATE_GROUP,
        ),
        (
            DIM_LENDER,
            [
                (*_LEI[:2], "Legal Entity Identifier"),
                _LENDER,
                ("first_year", _INT, "First year with a report, 2018 or later"),
                ("last_year", _INT, "Newest year with a report"),
                ("last_records", _LONG, "Records in that year, also loans that it bought"),
            ],
            1,
            "Banks, credit unions and mortgage companies that report their mortgages in the United States",
            rules.LENDER,
        ),
        (
            LENDER,
            [
                _LEI,
                _YEAR,
                _LENDER,
                ("lender_rank", _INT, "1 made the most mortgages in that year"),
                ("records", _LONG, "Records that it reported, also loans that it bought from others"),
                *_FIGURES,
                ("share_pct", _NUM, "Part of all mortgages made in the United States, %"),
                _CHANGES[0],
                *_LENT,
                *_BY_PURPOSE,
            ],
            2,
            "The 100 largest mortgage lenders of the United States in each year since 2018, such as Rocket Mortgage: "
            "loans, market share and how often they say no",
            rules.LENDER_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _table(names: tuple[str, ...], rows: list[tuple], run: str) -> pa.Table:
    out = pa.table(dict(zip(names, zip(*rows, strict=True), strict=True)))
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", run), ("_ingested_at", now)):
        out = out.append_column(name, pa.repeat(value, out.num_rows))
    return out


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0, today: dt.date | None = None) -> StepOutcome:
    """The first load asks 3,350 small questions, which takes four minutes. Later one for each year tells whether its
    numbers changed, and only such a year is read again. A year is written when all of it is there, so a run that stops
    goes on where it was."""
    ensure_namespace(ctx.catalog, "brz_mortgages", {"comment": f"Bronze: mortgages, as delivered. {CREDIT}"})
    counts = ensure_table(
        ctx.catalog, COUNTS_RAW, COUNTS_RAW_SCHEMA, properties={"comment": f"Numbers as delivered. {CREDIT}"}
    )
    lenders = ensure_table(
        ctx.catalog, LENDERS_RAW, LENDERS_RAW_SCHEMA, properties={"comment": f"Lenders by year. {CREDIT}"}
    )
    here: dict[int, set[tuple]] = {}
    for r in ctx.sql(
        f"SELECT year, part, action, loans, amount FROM {_t(COUNTS_RAW)} "  # noqa: S608
        f"WHERE state IS NULL AND lei IS NULL AND split = '{BY_PURPOSE}'"
    ).to_pylist():
        here.setdefault(r["year"], set()).add((r["part"], r["action"], r["loans"], r["amount"]))
    url = get_settings().mortgages_url.rstrip("/")
    total, read = 0, []
    with client(transport) as http:
        found = source.years(http, url, today or dt.datetime.now(dt.UTC).date(), wait_s)
        for year, first in found.items():
            if here.get(year) == {r[4:] for r in first}:
                continue
            ctx.log(f"Reading {year}: {len(STATES)} states and the largest lenders")
            names = source.lenders(http, url, year, wait_s)
            rows = [*first, *source.read_year(http, url, year, wait_s), *source.read_lenders(http, url, names, wait_s)]
            for tbl, columns, new in (
                (lenders, ("year", "lei", "name", "records"), names),
                (counts, source.COLUMNS, rows),  # the last, because it says that the year is here
            ):
                tbl.overwrite(
                    conform(_table(columns, new, ctx.run_id), tbl),
                    overwrite_filter=EqualTo("year", year),
                    snapshot_properties={"olh.run_id": ctx.run_id},
                )
            total += len(rows)
            read.append(year)
    ctx.lineage([SOURCE], [COUNTS_RAW, LENDERS_RAW])
    if not read:
        return StepOutcome(rows_in=0, rows_out=0, message=f"Nothing changed since the last run, up to {max(found)}")
    return StepOutcome(rows_in=total, rows_out=total, message=f"{total:,} numbers of {', '.join(map(str, read))}")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_mortgages", {"comment": f"Silver: mortgages, checked. {CREDIT}"})
    con = duckdb.connect()
    parts = [
        (key, value, split.name, name, i)
        for key, split in SPLITS.items()
        for i, (value, name) in enumerate(split.groups.items(), 1)
    ]
    names = ("source_split", "source_part", "split", "part", "position")
    con.register("parts", pa.table(dict(zip(names, zip(*parts, strict=True), strict=True))))
    con.register("counts_raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(COUNTS_RAW)}"))  # noqa: S608
    con.execute(f"CREATE TABLE counts AS {sql.COUNT_SQL}")
    ((differ,),) = con.sql(sql.DIFFER_SQL).fetchall()
    ((states, years, country, rest),) = con.sql(
        "SELECT count(DISTINCT (place, year)) FILTER (place <> 'US'), count(DISTINCT year), "
        "sum(loans) FILTER (place = 'US'), sum(loans) FILTER (place <> 'US') "
        "FROM counts WHERE lei = '' AND split = 'Purpose'"
    ).fetchall()
    checks = [
        ctx.quality(COUNTS, "all six ways to divide a year have the same total", differ == 0, differ, 0),
        ctx.quality(
            COUNTS, "every state is there in every year", states == years * len(STATES), states, years * len(STATES)
        ),
        # Some records name no state, and a few are from Guam and the Virgin Islands
        ctx.quality(COUNTS, "the states add up to the country", 0.95 * country <= rest <= country, rest, country),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{differ} totals differ, {states} of {years * len(STATES)} years of states are there, and the states have "
            f"{rest:,} of {country:,} records"
        )
    tbl = ensure_table(ctx.catalog, COUNTS, COUNTS_SCHEMA, properties={"comment": f"Mortgages counted. {CREDIT}"})
    rows = con.sql("SELECT * FROM counts ORDER BY year, place, lei, split, position, action").to_arrow_table()
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    rows = rows.append_column("_batch_id", pa.repeat(ctx.run_id, rows.num_rows))
    rows = rows.append_column("_ingested_at", pa.repeat(now, rows.num_rows))
    tbl.overwrite(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([COUNTS_RAW], [COUNTS])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} numbers, checked")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, G, {"comment": f"Gold: mortgages in the United States. {CREDIT}"})
    con = duckdb.connect()
    con.register("states", pa.table({"state_code": list(STATES), "state_name": list(STATES.values())}))
    for name, ident in (("counts", COUNTS), ("lenders_raw", LENDERS_RAW)):
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    con.execute(f"CREATE TABLE dim_lender AS {sql.DIM_LENDER_SQL}")
    queries = {
        YEAR: sql.YEAR_SQL,
        STATE: sql.STATE_SQL,
        GROUP: sql.GROUP_SQL,
        STATE_GROUP: sql.STATE_GROUP_SQL,
        DIM_LENDER: "SELECT * FROM dim_lender",
        LENDER: sql.LENDER_SQL,
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([COUNTS, LENDERS_RAW], list(GOLD))
    n = sum(data.num_rows for data in ready.values())
    newest = ready[YEAR].to_pylist()[-1]
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(YEAR).current_snapshot().snapshot_id,
        message=f"{newest['year']}: {newest['loans']:,} mortgages, {newest['purchase_loans']:,} of them to buy a home. "
        f"Lenders said no to {newest['denied_pct']:.1f}%",
    )


pipeline = Pipeline(
    name="mortgages_medallion",
    title="US mortgages: Bronze → Silver → Gold",
    description="Loads the applications for a mortgage in the United States since 2018 and what the lender did, "
    "from the public HMDA data: 12 to 26 million records a year, counted by the service of the Consumer Financial "
    "Protection Bureau. Builds the country and each state by year, by purpose, kind of loan and home, race, ethnicity "
    "and sex, and the 100 largest lenders of each year with market share and how often they say no, in Gold.",
    domain="mortgages",
    example="In which states do lenders refuse mortgages the most often?",
    refresh=Refresh("15 9 * * 2"),
    joins=(
        Join(LENDER, DIM_LENDER, "lei"),
        Join(STATE, DIM_STATE, "state_code"),
        Join(STATE_GROUP, DIM_STATE, "state_code"),
    ),
    headlines=(
        Headline("Mortgages to buy a home in the USA", YEAR, "purchase_loans", "year", "loans"),
        Headline("Mortgage applications refused in the USA", YEAR, "denied_pct", "year"),
    ),
    topics=(
        "mortgage",
        "mortgages",
        "mortgage lenders",
        "home loan",
        "home loans",
        "refinancing",
        "refinance",
        "loans to buy a home",
        "refuse mortgages",
        "denied a mortgage",
        "denied mortgages",
        "mortgage applications",
        "fha loans",
        "va loans",
        "hmda",
        "rocket mortgage",
        "redlining",
    ),
    steps=[
        Step("ingest", "Ask for the years that changed", ingest, [SOURCE], [COUNTS_RAW, LENDERS_RAW]),
        Step("refine", "Check that all ways to count agree", refine, [COUNTS_RAW], [COUNTS]),
        Step("gold", "Country, states, groups and lenders", build_gold, [COUNTS, LENDERS_RAW], list(GOLD)),
    ],
)
