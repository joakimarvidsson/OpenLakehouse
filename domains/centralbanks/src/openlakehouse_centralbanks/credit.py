"""Credit medallion pipeline: how much households, companies and governments owe, from the Bank for International
Settlements (BIS) → Bronze → Silver → Gold (ADR-0168).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_credit.series_raw``          the quarters of three files as delivered, as text, one set for each edition
* ``slv_credit.observations``        one checked value for each figure, country and quarter
* ``slv_credit.areas``               countries and groups of countries, as the newest editions name them
* ``slv_credit.rejects``             rows that were set aside, with the reason
* ``gld_credit.dim_country``         location dimension: countries and groups of countries
* ``gld_credit.fct_country_quarter`` what each sector of a country owes, what the debt costs, and the credit gap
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
from pyiceberg.types import BooleanType, DateType, DoubleType, StringType

from . import source
from .countries import CREDIT_GROUPS, EURO_AREA, ISO3
from .credit_sql import (
    AREAS_SQL,
    CHECKS_SQL,
    DIM_COUNTRY_SQL,
    GAP_CHECK_SQL,
    MEASURES,
    QUARTER_SQL,
    SILVER_SQL,
)
from .pipeline import _META, CREDIT, Column, _schema, _t
from .rules import CREDIT_CONTRACT, CREDIT_QUARTER_CONTRACT

BRONZE = "brz_credit.series_raw"
SILVER = "slv_credit.observations"
AREAS = "slv_credit.areas"
REJECTS = "slv_credit.rejects"
DIM_COUNTRY = "gld_credit.dim_country"
QUARTER = "gld_credit.fct_country_quarter"
SOURCE = "https://data.bis.org/topics/TOTAL_CREDIT"

_ALL = {
    "frequency": "FREQ:Frequency",
    "area": "BORROWERS_CTY:Borrowers' country",
    "period": "TIME_PERIOD:Time period or range",
    "value": "OBS_VALUE:Observation Value",
    "status": "OBS_STATUS:Observation Status",
}
_LENT = {"borrower": "TC_BORROWERS:Borrowing sector", "lender": "TC_LENDERS:Lending sector"}
FILES: dict[str, tuple[str, dict[str, str]]] = {
    "total_credit": (
        "WS_TC_csv_flat.zip",
        _ALL
        | _LENT
        | {"kind": "VALUATION:Valuation method", "unit": "UNIT_TYPE:Unit type", "breaks": "TC_ADJUST:Adjustment"},
    ),
    "debt_service": (
        "WS_DSR_csv_flat.zip",
        _ALL | {"borrower": "DSR_BORROWERS:Borrowers", "unit": "UNIT_MEASURE:Unit of measure"},
    ),
    "credit_gap": (
        "WS_CREDIT_GAP_csv_flat.zip",
        _ALL | _LENT | {"kind": "CG_DTYPE:Credit gap data type", "unit": "UNIT_MEASURE:Unit of measure"},
    ),
}
COLUMNS = (*_ALL, *_LENT, "kind", "unit", "breaks")

BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "total_credit, debt_service or credit_gap"),
        *((c, StringType(), "As delivered") for c in COLUMNS),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
_COUNTRY: Column = (
    "country_code",
    StringType(),
    f"ISO code of three letters, such as SWE. {EURO_AREA} is the euro area, G20, ADVANCED, EMERGING and ALL are other "
    "groups: leave groups out of a ranking or a sum with dim_country.is_group. Joins to dim_country",
)
SILVER_SCHEMA = _schema(
    [
        ("item", StringType(), "What the value is, such as households_pct_gdp or gap_pp: never mix them"),
        _COUNTRY,
        ("quarter_start", DateType(), "First day of the quarter"),
        ("value", DoubleType(), "Percent of GDP, billion US dollars, percent of income or percentage points"),
        *_META,
    ],
    key=3,
)
_ABOUT: list[Column] = [
    _COUNTRY,
    ("country_name", StringType(), "Name in English"),
    ("iso2", StringType(), "Code of two letters, as the BIS writes it. XM is the euro area"),
    ("is_group", BooleanType(), "The euro area or another group of countries, not a country"),
]
AREAS_SCHEMA = _schema([*_ABOUT, *_META], key=1)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "total_credit, debt_service or credit_gap"),
        ("area", StringType(), "Country as delivered"),
        ("period", StringType(), "Quarter as delivered"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_WHO = {
    "households": "Debt of households, and of charities and the like",
    "companies": "Debt of companies that are not banks or other financial firms",
    "private": "Debt of households and companies together",
    "banks": "The part of the private debt that banks of the country lent. The rest: bonds, funds, abroad",
    "government": "Debt of the government at face value: use this one to compare countries",
    "government_market": "Debt of the government at market value: lower when interest rates are high. Fewer countries",
    "total": "Debt of households, companies and the government together",
}
_SERVICE = "Interest and repayments of {} as % of their income. Compare a country with its own past, not with others"
_WORDS = {
    **{f"{w}_pct_gdp": f"{doc}, % of GDP" for w, doc in _WHO.items()},
    **{f"{w}_usd_bn": f"{doc}, billion US dollars" for w, doc in _WHO.items()},
    "private_service_pct": _SERVICE.format("households and companies"),
    "households_service_pct": _SERVICE.format("households"),
    "companies_service_pct": _SERVICE.format("companies"),
    "gap_trend_pct": "Long trend of the private debt, % of GDP, as the BIS calculates it",
    "gap_pp": "Credit gap: private debt above or below its long trend, in percentage points of GDP. 10 or more is a "
    "warning sign for banks in the rules of Basel",
}
_CHANGE = "How much {} rose in {}, in percentage points of GDP"
GOLD: dict[str, tuple[Any, str]] = {
    DIM_COUNTRY: (
        _schema(
            [
                *_ABOUT,
                ("first_quarter", DateType(), "First day of the first quarter with a figure"),
                ("last_quarter", DateType(), "First day of the newest quarter with a figure"),
                ("has_debt_service", BooleanType(), "The BIS also says what the debt costs"),
            ],
            key=1,
        ),
        f"Countries and groups of countries. Join on country_code. {CREDIT}",
    ),
    QUARTER: (
        _schema(
            [
                _COUNTRY,
                ("quarter_end", DateType(), "Last day of the quarter"),
                ("quarter_start", DateType(), "First day of the quarter"),
                *((m[0], DoubleType(), _WORDS[m[0]]) for m in MEASURES if m[0] in _WORDS),
                (
                    "banks_share_pct",
                    DoubleType(),
                    "Share of the private debt that banks of the country lent, %. Empty where the two do not fit",
                ),
                ("households_change_1y_pp", DoubleType(), _CHANGE.format("households_pct_gdp", "a year")),
                ("companies_change_1y_pp", DoubleType(), _CHANGE.format("companies_pct_gdp", "a year")),
                ("private_change_1y_pp", DoubleType(), _CHANGE.format("private_pct_gdp", "a year")),
                ("private_change_5y_pp", DoubleType(), _CHANGE.format("private_pct_gdp", "five years")),
                ("government_change_1y_pp", DoubleType(), _CHANGE.format("government_pct_gdp", "a year")),
                ("government_change_5y_pp", DoubleType(), _CHANGE.format("government_pct_gdp", "five years")),
            ],
            key=2,
        ),
        "What households, companies and governments of 43 countries owe by quarter, what the debt costs "
        f"and the credit gap. Join dim_country on country_code. {CREDIT}; changes are calculated here",
    ),
}


# ---------------------------------------------------------------------------------------------- steps
def _read(body: bytes, name: str) -> pa.Table:
    """The quarters. Total credit is there many times: in the money of the country, in dollars, as % of GDP and at
    purchasing power, and with and without its breaks. Dollars and % of GDP are kept, adjusted for breaks."""
    wanted = FILES[name][1]
    parts = [pa.schema([(c, pa.string()) for c in COLUMNS]).empty_table()]
    for rows in source.batches(body, f"the file {name} of the BIS", wanted):
        kept = pc.equal(rows["frequency"], "Q: Quarterly")  # rows without one describe a series
        if name == "total_credit":
            unit = rows["unit"]
            kept = pc.and_(kept, pc.or_(pc.starts_with(unit, "770:"), pc.starts_with(unit, "USD:")))
            kept = pc.and_(kept, pc.starts_with(rows["breaks"], "A:"))
        parts.append(rows.filter(kept))
    return pa.concat_tables(parts, promote_options="default")


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_credit", {"comment": f"Bronze: what countries owe, as delivered. {CREDIT}"})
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
                raise DataQualityError(f"the file {name} of the BIS has no quarters")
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
    ensure_namespace(ctx.catalog, "slv_credit", {"comment": f"Silver: checked debt. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked values. {CREDIT}"})
    areas = ensure_table(ctx.catalog, AREAS, AREAS_SCHEMA, properties={"comment": f"Countries. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest editions that were set aside"}
    )
    con = duckdb.connect()
    # Only the groups have a name of ours: the BIS calls them "4T: Emerging market economies (aggregate)".
    names = {i: (c, None, c == EURO_AREA) for i, c in ISO3.items()} | {i: (*g, True) for i, g in CREDIT_GROUPS.items()}
    con.register(
        "countries",
        pa.table(
            {
                "iso2": list(names),
                "country_code": [n[0] for n in names.values()],
                "name": pa.array([n[1] for n in names.values()], pa.string()),
                "is_group": [n[2] for n in names.values()],
            }
        ),
    )
    keys = ("item", "dataset", "borrower", "lender", "kind", "unit")
    con.register("measures", pa.Table.from_pylist([dict(zip(keys, m, strict=True)) for m in MEASURES]))
    newest = f"SELECT dataset, max(_ingested_at) FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
    con.register("batch", ctx.sql(f"SELECT * FROM {_t(BRONZE)} WHERE (dataset, _ingested_at) IN ({newest})"))  # noqa: S608
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT item, country_code, quarter_start, value, _batch_id, _ingested_at FROM sorted "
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
    validate(ctx, SILVER, CREDIT_CONTRACT, good)
    for table, data in ((rejects, bad), (areas, con.sql(f"{AREAS_SQL} ORDER BY 1").to_arrow_table()), (tbl, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, AREAS, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_credit", {"comment": f"Gold: what countries owe. {CREDIT}"})
    con = duckdb.connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("areas", ctx.sql(f"SELECT * FROM {_t(AREAS)}"))
    con.execute(f"CREATE TABLE quarters AS {QUARTER_SQL}")
    built = {
        DIM_COUNTRY: con.sql(f"{DIM_COUNTRY_SQL} ORDER BY 1").to_arrow_table(),
        QUARTER: con.sql("SELECT * FROM quarters ORDER BY country_code, quarter_end").to_arrow_table(),
    }
    ((sectors, sectors_off, totals, totals_off),) = con.execute(CHECKS_SQL).fetchall()
    ((gaps, gaps_off),) = con.execute(GAP_CHECK_SQL).fetchall()
    checks = [
        ctx.quality(QUARTER, name, n > 0 and off <= 0.01 * n, f"{off} of {n} differ", "at most 1%")
        for name, n, off in (
            ("households and companies add up to the private debt", sectors, sectors_off),
            ("private and government debt add up to the total", totals, totals_off),
            ("the credit gap is measured from the same private debt", gaps, gaps_off),
        )
    ]
    if not all(checks):
        raise DataQualityError("the debts of the sectors do not fit together")
    validate(ctx, QUARTER, CREDIT_QUARTER_CONTRACT, built[QUARTER])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, AREAS], list(built))
    rows = built[QUARTER].num_rows
    return StepOutcome(
        rows_in=con.sql("SELECT count(*) FROM observations").fetchall()[0][0],
        rows_out=rows,
        snapshot_id=ctx.catalog.load_table(QUARTER).current_snapshot().snapshot_id,
        message=f"{rows} quarters of {built[DIM_COUNTRY].num_rows} countries and groups",
    )


pipeline = Pipeline(
    name="credit_medallion",
    title="What countries owe: Bronze → Silver → Gold",
    description="Loads the debt of households, companies and governments of 43 countries by quarter, as % of GDP and "
    "in dollars, what it costs them, and the credit gap that warns of banking crises, from the Bank for International "
    "Settlements. Builds a location dimension and one row for each country and quarter in Gold.",
    domain="centralbanks",
    example="Which countries have the most household debt compared with GDP?",
    refresh=Refresh("0 9 * * 4"),
    headlines=(
        Headline(
            "Debt of US households",
            QUARTER,
            "households_pct_gdp",
            "quarter_start",
            "% of GDP",
            "country_code = 'USA'",
        ),
    ),
    joins=(
        Join(QUARTER, DIM_COUNTRY, "country_code"),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "household debt",
        "debt of households",
        "households owe",
        "corporate debt",
        "debt of companies",
        "companies owe",
        "private debt",
        "total debt",
        "debt to gdp",
        "debt compared with gdp",
        "credit gap",
        "credit to gdp",
        "credit boom",
        "debt service",
        "leverage of households",
    ),
    steps=[
        Step("ingest", "Download three files and append new editions", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE], [SILVER, AREAS, REJECTS]),
        Step("build_gold", "Build countries and their quarters", build_gold, [SILVER, AREAS], [DIM_COUNTRY, QUARTER]),
    ],
)
