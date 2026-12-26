"""Complaints medallion pipeline: what people in the United States complain about to the Consumer Financial Protection
Bureau (CFPB) → Bronze → Silver → Gold (ADR-0156). It loads how many there are, not what people wrote.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_complaints.answers_raw``       the service's answers for each quarter and product, as JSON (append-only)
* ``slv_complaints.counts``            one number for each quarter, product and company, state, problem or answer
* ``gld_complaints.dim_product``       the products under one name for all years, in plain words
* ``gld_complaints.dim_state``         location dimension: states, territories and the armed forces, with their people
* ``gld_complaints.dim_company``       every company, with the product that most complaints are about
* ``gld_complaints.fct_company_quarter``, ``fct_state_quarter``, ``fct_issue_quarter``, ``fct_product_quarter``
"""

from __future__ import annotations

import datetime as dt
import json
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
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .places import OTHERS, POPULATION
from .products import KEY_OF, PRODUCTS
from .rules import COMPANY_CONTRACT, ISSUE_CONTRACT, PRODUCT_CONTRACT, STATE_CONTRACT
from .transforms import COMPANY_SQL, DIM_COMPANY_SQL, ISSUE_SQL, PRODUCT_SQL, STATE_SQL, SUMS_SQL

BRONZE = "brz_complaints.answers_raw"
SILVER = "slv_complaints.counts"
DIM_PRODUCT = "gld_complaints.dim_product"
DIM_STATE = "gld_complaints.dim_state"
DIM_COMPANY = "gld_complaints.dim_company"
COMPANY = "gld_complaints.fct_company_quarter"
STATE = "gld_complaints.fct_state_quarter"
ISSUE = "gld_complaints.fct_issue_quarter"
PRODUCT = "gld_complaints.fct_product_quarter"
SOURCE = "https://www.consumerfinance.gov/data-research/consumer-complaints"
CREDIT = "Source: Consumer Financial Protection Bureau, consumer complaint database"
FIRST_YEAR = 2012  # the database starts in December 2011
MAX_YEARS = 20
# A complaint is published after 15 days at the latest, so a quarter is whole a month after its end.
SETTLED = dt.timedelta(days=30)

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_QUARTER: Column = ("quarter_end", DateType(), "Last day of the quarter in which the complaints came")
_PRODUCT: Column = ("product_key", StringType(), "Product, such as mortgage or credit_reporting: joins to dim_product")
_FIGURES: list[Column] = [
    ("complaints", LongType(), "How many complaints. Add up products, states or quarters as you like"),
    ("change_1y_pct", DoubleType(), "Compared with the same quarter a year before, %. Below zero: fewer"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        _QUARTER,
        ("product", StringType(), "Product as the CFPB writes it. Empty: all of them"),
        ("total", LongType(), "All complaints of this answer"),
        ("answer", StringType(), "The numbers as delivered, as JSON"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        _QUARTER,
        ("product", StringType(), "Product as the CFPB writes it"),
        ("part", StringType(), "company, state, issue, timely or company_response"),
        ("value", StringType(), "Which company, state, problem or answer"),
        ("product_key", StringType(), "Product under one name for all years"),
        ("complaints", LongType(), "How many"),
        ("total", LongType(), "All complaints of the product in the quarter"),
        ("everything", LongType(), "All complaints in the quarter"),
        *_META,
    ],
    key=4,
)
_ABOUT = "They are no sample of all customers, and large companies have more. Never says who is right"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_PRODUCT: (
        _schema(
            [
                ("product_key", StringType(), "The key that the facts join to, such as mortgage"),
                ("product", StringType(), "Name, such as Mortgages"),
                ("meaning", StringType(), "What it is, in plain words"),
            ],
            key=1,
        ),
        "Financial products that people complain about, under one name for all years",
    ),
    DIM_STATE: (
        _schema(
            [
                ("state_code", StringType(), "Two letters, such as CA, which fct_state_quarter joins to"),
                ("state", StringType(), "Name, such as California"),
                ("kind", StringType(), "state, territory, associated (islands) or military (mail of the armed forces)"),
                ("region", StringType(), "Region of the US Census Bureau: Northeast, Midwest, South or West"),
                ("division", StringType(), "Division of the US Census Bureau, such as Pacific"),
                ("population", LongType(), "People on 1 July 2025, US Census Bureau. Empty for small islands"),
            ],
            key=1,
        ),
        "US states, territories and the armed forces where people who complain live",
    ),
    DIM_COMPANY: (
        _schema(
            [
                ("company", StringType(), "Company as the CFPB writes it, such as WELLS FARGO & COMPANY"),
                ("main_product_key", StringType(), "Product that most complaints about it are about"),
                ("complaints", LongType(), "All loaded complaints"),
                ("first_quarter", DateType(), "First loaded quarter with a complaint"),
                ("last_quarter", DateType(), "Last loaded quarter with a complaint"),
            ],
            key=1,
        ),
        "Banks, credit bureaus, lenders and debt collectors that people complain about",
    ),
    COMPANY: (
        _schema([("company", StringType(), "Company: joins to dim_company"), _PRODUCT, _QUARTER, *_FIGURES], key=3),
        f"Complaints about each US bank, credit bureau, lender and debt collector by product and quarter. {_ABOUT}. "
        "Join dim_company on company and dim_product on product_key",
    ),
    STATE: (
        _schema(
            [
                ("state_code", StringType(), "State where the person lives: joins to dim_state"),
                _PRODUCT,
                _QUARTER,
                *_FIGURES,
                ("per_100k_people", DoubleType(), "Complaints for each 100,000 people. Use it to compare states"),
            ],
            key=3,
        ),
        f"Complaints by US state, product and quarter. {_ABOUT}. Join dim_state on state_code and dim_product on "
        "product_key. A few complaints name no state",
    ),
    ISSUE: (
        _schema([("issue", StringType(), "The problem, in the CFPB's words"), _PRODUCT, _QUARTER, *_FIGURES], key=3),
        f"What is wrong: complaints by problem, product and quarter. {_ABOUT}. The CFPB changed the names of problems "
        "in 2017, 2023 and 2026. Join dim_product on product_key",
    ),
    PRODUCT: (
        _schema(
            [
                _PRODUCT,
                _QUARTER,
                *_FIGURES,
                ("share_pct", DoubleType(), "Part of all complaints of the quarter, %"),
                ("timely_pct", DoubleType(), "How many the companies answered in time, %"),
                ("money_back_pct", DoubleType(), "How many ended with money for the customer, % of closed ones"),
                ("other_relief_pct", DoubleType(), "How many ended with other help, such as a corrected report, %"),
                ("in_progress", LongType(), "How many the companies still work on"),
            ],
            key=2,
        ),
        f"Complaints by product and quarter, and how the companies answered. {_ABOUT}. Join dim_product on product_key",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def wanted(p: dict[str, Any], today: dt.date | None = None) -> list[tuple[dt.date, dt.date]]:
    """First and last day of each quarter that is over and published."""
    day = (today or dt.datetime.now(dt.UTC).date()) - SETTLED
    last = min(int(p.get("end_year") or day.year), day.year)
    out = []
    for year in range(max(last - int(p["years"]), FIRST_YEAR), last + 1):
        for month in (1, 4, 7, 10):
            after = dt.date(year + month // 10, (month + 3) % 12, 1)
            if after - dt.timedelta(days=1) <= day:
                out.append((dt.date(year, month, 1), after - dt.timedelta(days=1)))
    return out[-4 * int(p["years"]) :]


def check(p: dict[str, Any]) -> None:
    if not 1 <= int(p["years"]) <= MAX_YEARS:
        raise ValueError(f"years must be from 1 to {MAX_YEARS}")
    this_year = dt.datetime.now(dt.UTC).year
    if p.get("end_year") is not None and not FIRST_YEAR <= int(p["end_year"]) <= this_year:
        raise ValueError(f"end_year must be from {FIRST_YEAR} to {this_year}")
    if not wanted(p):
        raise ValueError("no quarter of these years is published yet")


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    quarters = wanted(ctx.params)
    ensure_namespace(ctx.catalog, "brz_complaints", {"comment": f"Bronze: answers as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    answers: list[source.Answer] = []
    with source.client() as http:
        for start, end in quarters:
            found = source.quarter(http, get_settings().complaints_url, start, end)
            ctx.log(f"{start} to {end}: {found[0].total} complaints about {len(found) - 1} products")
            answers += found
    empty = [str(a.quarter_end) for a in answers if not a.product and not a.total]
    if not ctx.quality(BRONZE, "each quarter has complaints", not empty, ", ".join(empty) or "all", "all"):
        raise DataQualityError(f"The CFPB has no complaints for the quarters that end on {', '.join(empty)}")
    n = len(answers)
    data = pa.table(
        {
            "quarter_end": [a.quarter_end for a in answers],
            "product": [a.product for a in answers],
            "total": [a.total for a in answers],
            "answer": [json.dumps(a.parts) for a in answers],
            "_source": [SOURCE] * n,
            "_batch_id": [ctx.run_id] * n,
            "_ingested_at": pa.array([dt.datetime.now(dt.UTC)] * n, pa.timestamp("us", tz="UTC")),
        }
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{len(quarters)} quarters, {n} answers")


def _rows(answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    everything = {a["quarter_end"]: a["total"] for a in answers if not a["product"]}
    kept = ("quarter_end", "product", "total", "_batch_id", "_ingested_at")
    return [
        {
            **{k: a[k] for k in kept},
            "part": part,
            "value": value,
            "complaints": n,
            "product_key": KEY_OF.get(a["product"].lower(), "other"),
            "everything": everything[a["quarter_end"]],
        }
        for a in answers
        if a["product"]
        for part, counts in json.loads(a["answer"]).items()
        for value, n in counts.items()
    ]


def refine(ctx: StepContext) -> StepOutcome:
    """The newest answers for each quarter, one number in each row. The service still adds complaints and answers of
    companies to earlier quarters, so a quarter that was asked for again is replaced."""
    ensure_namespace(ctx.catalog, "slv_complaints", {"comment": f"Silver: numbers of complaints. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked numbers. {CREDIT}"})
    newest = ctx.sql(
        f"SELECT * FROM {_t(BRONZE)} "
        "QUALIFY _ingested_at = max(_ingested_at) OVER (PARTITION BY quarter_end) ORDER BY quarter_end, product"
    )
    rows = _rows(newest.to_pylist())
    unknown = sorted({r["product"] for r in rows if r["product_key"] == "other"})
    ctx.quality(SILVER, "every product is known", not unknown, ", ".join(unknown) or "all", "all", warn_only=True)
    data = pa.Table.from_pylist(rows)
    con = duckdb.connect()
    con.register("counts", data)
    off = con.execute(SUMS_SQL).fetchall()
    ((given, stated),) = con.execute(
        "SELECT sum(complaints) FILTER (part = 'timely'), sum(complaints) FILTER (part = 'state') FROM counts"
    ).fetchall()
    checks = [
        ctx.quality(
            SILVER,
            "companies, problems and answers add up to all complaints",
            not off,
            "; ".join(f"{q} {p} {part}: {a} of {b}" for q, p, part, a, b in off[:3]) or "all",
            "all",
        ),
        ctx.quality(SILVER, "nearly every complaint has a state", stated >= 0.9 * given, f"{stated} of {given}", "90%"),
    ]
    if not all(checks):
        raise DataQualityError("the numbers of the CFPB do not add up: its service may have changed")
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER])
    return StepOutcome(rows_in=newest.num_rows, rows_out=data.num_rows, message=f"{data.num_rows} numbers")


def _states() -> pa.Table:
    rows = [
        {"state_code": c, "state": n, "kind": "state", "region": r, "division": d} for c, (n, r, d) in STATES.items()
    ] + [{"state_code": c, "state": n, "kind": k, "region": None, "division": None} for c, (n, k) in OTHERS.items()]
    return pa.Table.from_pylist([r | {"population": POPULATION.get(str(r["state_code"]))} for r in rows])


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_complaints", {"comment": f"Gold: complaints about financial products. {CREDIT}"})
    con = duckdb.connect()
    con.register("silver", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.execute(
        "CREATE TABLE counts AS SELECT * REPLACE (CASE WHEN part = 'state' AND length(value) > 2 "
        "THEN 'UM' ELSE value END AS value) FROM silver"
    )
    states = _states()
    con.register("states", states)
    products = [{"product_key": k, "product": n, "meaning": m} for k, (n, m, _) in PRODUCTS.items()]
    products.append({"product_key": "other", "product": "Others", "meaning": "Products with a name that is new"})
    built = {
        DIM_PRODUCT: pa.Table.from_pylist(products),
        DIM_STATE: states,
        DIM_COMPANY: con.sql(DIM_COMPANY_SQL).to_arrow_table(),
        COMPANY: con.sql(COMPANY_SQL).to_arrow_table(),
        STATE: con.sql(STATE_SQL).to_arrow_table(),
        ISSUE: con.sql(ISSUE_SQL).to_arrow_table(),
        PRODUCT: con.sql(PRODUCT_SQL).to_arrow_table(),
    }
    lost = sorted(set(built[STATE]["state_code"].to_pylist()) - set(states["state_code"].to_pylist()))
    if not ctx.quality(STATE, "every state_code is in dim_state", not lost, ", ".join(lost) or "all", "all"):
        raise DataQualityError(f"unknown places in the complaints: {', '.join(lost)}")
    for ident, contract in (
        (COMPANY, COMPANY_CONTRACT),
        (STATE, STATE_CONTRACT),
        (ISSUE, ISSUE_CONTRACT),
        (PRODUCT, PRODUCT_CONTRACT),
    ):
        validate(ctx, ident, contract, built[ident])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    ((total, newest),) = con.execute(
        "SELECT sum(complaints)::BIGINT, max(quarter_end) FROM counts WHERE part = 'timely'"
    ).fetchall()
    return StepOutcome(
        rows_in=con.execute("SELECT count(*) FROM counts").fetchall()[0][0],
        rows_out=sum(built[t].num_rows for t in (COMPANY, STATE, ISSUE, PRODUCT)),
        snapshot_id=ctx.catalog.load_table(COMPANY).current_snapshot().snapshot_id,
        message=f"{total} complaints about {built[DIM_COMPANY].num_rows} companies up to {newest}",
    )


pipeline = Pipeline(
    name="complaints_medallion",
    title="Complaints about banks and lenders: Bronze → Silver → Gold",
    description="Loads how many people complained about US banks, credit bureaus, lenders and debt collectors since "
    "2012, by company, product, state, problem and quarter, from the Consumer Financial Protection Bureau. Builds "
    "dimensions of companies, products and states, changes in a year, and how companies answered in Gold.",
    domain="complaints",
    example="Which banks have the most complaints about credit cards?",
    refresh=Refresh("50 7 * * 4", params={"years": 1, "end_year": None}),
    joins=(
        Join(COMPANY, DIM_COMPANY, "company"),
        Join(COMPANY, DIM_PRODUCT, "product_key"),
        Join(STATE, DIM_STATE, "state_code"),
        Join(STATE, DIM_PRODUCT, "product_key"),
        Join(ISSUE, DIM_PRODUCT, "product_key"),
        Join(PRODUCT, DIM_PRODUCT, "product_key"),
        Join(DIM_COMPANY, DIM_PRODUCT, "main_product_key", "product_key"),
        Join(DIM_STATE, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "consumer complaint",
        "complaints about",
        "complain about",
        "cfpb",
        "credit bureau",
        "credit reporting",
        "debt collector",
        "debt collection",
        "equifax",
        "transunion",
        "experian",
    ),
    params=[
        Param("years", "integer", 5, "How many years to load, up to the last quarter that is over"),
        Param("end_year", "integer", None, "Last year to load, from 2012. Empty: up to now"),
    ],
    steps=[
        Step("ingest", "Ask for the complaints of each quarter and product", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Take the newest answers and check that they add up", refine, [BRONZE], [SILVER]),
        Step("build_gold", "Build companies, products, states and their quarters", build_gold, [SILVER], list(GOLD)),
    ],
    validate=check,
)
