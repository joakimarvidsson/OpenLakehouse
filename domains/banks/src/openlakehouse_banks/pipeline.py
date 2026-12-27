"""US banks medallion pipeline: banks, their quarters and failures of the Federal Deposit Insurance Corporation (FDIC)
→ Bronze → Silver → Gold (ADR-0140).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_us_banks.financials_raw``  figures of each bank and quarter as delivered, as text, the newest edition of each
* ``brz_us_banks.banks_raw``       the FDIC's list of banks as delivered
* ``brz_us_banks.failures_raw``    the FDIC's list of failures as delivered
* ``slv_us_banks.bank_quarters``   checked figures in dollars
* ``slv_us_banks.banks``           one row for each bank, open or closed
* ``slv_us_banks.states``          states, and territories with banks
* ``slv_us_banks.failures``        checked failures
* ``slv_us_banks.rejects``         rows that were set aside, with the reason
* ``gld_us_banks.dim_bank``        location dimension: name, city, state, coordinates, kind, regulator, open or closed
* ``gld_us_banks.dim_state``       states and territories
* ``gld_us_banks.fct_bank_quarter`` size, deposits, loans, hidden losses and profit of each bank and quarter
* ``gld_us_banks.fct_bank_failure`` one row for each bank that failed or was helped since 1934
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
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.expressions import In
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import source
from .codes import CLASSES, NO_STATES, OUTCOMES, REGULATORS
from .rules import BANK_CONTRACT, FAILURE_CONTRACT, QUARTER_CONTRACT
from .transforms import (
    BANKS_SQL,
    CHECKS_SQL,
    DIM_BANK_SQL,
    FAILURE_SQL,
    FAILURES_SQL,
    QUARTER_SQL,
    SILVER_SQL,
    STATES_SQL,
)

FINANCIALS = "brz_us_banks.financials_raw"
BANKS_RAW = "brz_us_banks.banks_raw"
FAILURES_RAW = "brz_us_banks.failures_raw"
QUARTERS = "slv_us_banks.bank_quarters"
BANKS = "slv_us_banks.banks"
STATES = "slv_us_banks.states"
FAILURES = "slv_us_banks.failures"
REJECTS = "slv_us_banks.rejects"
DIM_BANK = "gld_us_banks.dim_bank"
DIM_STATE = "gld_us_banks.dim_state"
QUARTER = "gld_us_banks.fct_bank_quarter"
FAILURE = "gld_us_banks.fct_bank_failure"
SOURCE = "https://api.fdic.gov/banks"
CREDIT = "Source: Federal Deposit Insurance Corporation, api.fdic.gov"
FIRST_YEAR = 1984  # the FDIC has figures from this year on
REVISED = 5  # banks correct their reports for about a year

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_BANK: Column = ("bank_id", LongType(), "Number of the bank's FDIC certificate. Joins to dim_bank")
_STATE: Column = ("state_code", StringType(), "State of two letters, such as CA. Joins to dim_state")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _raw(columns: dict[str, str]) -> Schema:
    """As text, each column with the FDIC's name of it."""
    return _schema(
        [
            *((ours, StringType(), f"{name}, as delivered") for ours, name in columns.items()),
            ("edition", StringType(), "Name of the FDIC's edition"),
            *_META,
        ]
    )


_QUARTER_END: Column = ("quarter_end", DateType(), "Last day of the quarter")
SILVER: dict[str, tuple[Schema, str]] = {
    QUARTERS: (
        _schema(
            [
                _BANK,
                _QUARTER_END,
                ("assets_usd", DoubleType(), "All that the bank owns"),
                ("deposits_usd", DoubleType(), "All deposits, also those in other countries"),
                ("domestic_deposits_usd", DoubleType(), "Deposits in the United States"),
                ("uninsured_deposits_usd", DoubleType(), "Deposits above the insured amount. 0: not reported"),
                ("loans_usd", DoubleType(), "Loans and leases, before reserves. Never add quarters"),
                ("bad_loans_usd", DoubleType(), "Loans that are 90 days late or that earn no interest any more"),
                ("securities_usd", DoubleType(), "Bonds and other securities, as they stand in the books"),
                ("held_at_cost_usd", DoubleType(), "Securities held to maturity, at what they cost"),
                ("held_at_market_usd", DoubleType(), "The same securities, at what they are worth now"),
                ("equity_usd", DoubleType(), "What belongs to the owners"),
                ("net_income_usd", DoubleType(), "Profit of the quarter"),
                ("equity_pct", DoubleType(), "Equity as a share of assets, as the FDIC gives it"),
                ("return_on_assets_pct", DoubleType(), "Profit of the quarter, by year, as a share of assets"),
                ("interest_margin_pct", DoubleType(), "Interest earned minus interest paid, by year"),
                ("employees", DoubleType(), "People, as full-time jobs"),
                ("offices", DoubleType(), "Offices in the United States"),
                *_META,
            ],
            key=2,
        ),
        "Checked figures of insured banks, in dollars",
    ),
    STATES: (
        _schema(
            [
                _STATE,
                ("state_name", StringType(), "Name"),
                ("kind", StringType(), "state, district, territory or associated state"),
                ("fdic_region", StringType(), "Office of the FDIC that looks after it"),
            ],
            key=1,
        ),
        "States, and territories with banks",
    ),
}
_ABOUT: list[Column] = [
    ("is_active", BooleanType(), "The bank is open today"),
    ("latitude", DoubleType(), "Of the main office, in degrees north. Empty: not known"),
    ("longitude", DoubleType(), "Of the main office, in degrees east: below 0 in America"),
    ("metro_area", StringType(), "City with its surroundings, such as San Jose-Sunnyvale-Santa Clara, CA"),
    ("bank_class", StringType(), "Kind of bank, such as National bank"),
    ("regulator", StringType(), "Who supervises it"),
    ("specialization", StringType(), "What it lends for most, such as Agricultural Specialization"),
    ("holding_company", StringType(), "Company that owns the bank. Empty: none is known"),
    ("opened_on", DateType(), "When it began"),
    ("insured_since", DateType(), "Since when its deposits are insured"),
    ("closed_on", DateType(), "When it failed or became part of another bank. Empty: it is open"),
    ("successor_bank_id", LongType(), "Bank that has its business today, for one that closed"),
    ("last_quarter", DateType(), "Last quarter with figures in fct_bank_quarter. Empty: none are loaded"),
]
_PLACE: list[Column] = [
    ("bank_name", StringType(), "Name today, or the last one"),
    ("city", StringType(), "City of the main office"),
    ("county", StringType(), "County of the main office"),
    _STATE,
]
SILVER[BANKS] = (
    _schema([("bank_id", LongType(), "Number of the bank's FDIC certificate"), *_PLACE, *_ABOUT, *_META], key=1),
    "Banks of the United States, open and closed",
)
_FAILURE: list[Column] = [
    ("failure_id", LongType(), "The FDIC's number of the event"),
    ("bank_id", LongType(), "FDIC certificate. Joins to dim_bank. Empty: a bank of early years without one"),
    ("bank_name", StringType(), "Name of the bank then"),
    ("city", StringType(), "City then"),
    _STATE,
    ("failed_on", DateType(), "Day that it failed or was helped"),
    ("kind", StringType(), "failure, or assistance for a bank that stayed open"),
    ("how_resolved", StringType(), "What became of the deposits, such as Sold with all deposits"),
    ("acquirer", StringType(), "Bank that took it over. Empty: none"),
    ("assets_usd", DoubleType(), "Assets in its last report"),
    ("deposits_usd", DoubleType(), "Deposits in its last report"),
    ("loss_usd", DoubleType(), "What it cost the insurance, as estimated now. Empty: not known"),
]
SILVER[FAILURES] = (_schema([*_FAILURE, *_META], key=1), "Failures, and banks that were helped, since 1934")
SILVER[REJECTS] = (
    _schema(
        [
            ("dataset", StringType(), "financials or failures"),
            ("id", StringType(), "Number of the bank or failure as delivered"),
            ("period", StringType(), "Quarter or day as delivered"),
            ("reason", StringType(), "Why it was set aside"),
            *_META,
        ]
    ),
    "Rows that were set aside",
)
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_STATE: (SILVER[STATES][0], f"States, and territories with banks. Join on state_code. {CREDIT}"),
    DIM_BANK: (
        _schema([_BANK, *_PLACE, ("state_name", StringType(), "Name of the state"), *_ABOUT], key=1),
        f"Every bank of the United States, open and closed, with its place. Join on bank_id. {CREDIT}",
    ),
    QUARTER: (
        _schema(
            [
                _BANK,
                _QUARTER_END,
                ("assets_usd", DoubleType(), "All that the bank owns"),
                ("deposits_usd", DoubleType(), "All deposits"),
                ("domestic_deposits_usd", DoubleType(), "Deposits in the United States"),
                (
                    "uninsured_deposits_usd",
                    DoubleType(),
                    "Deposits above the insured amount, as estimated by the bank. Empty: only banks with more than a "
                    "billion dollars report it",
                ),
                ("uninsured_pct", DoubleType(), "The same as a share of domestic deposits, %"),
                ("loans_usd", DoubleType(), "Loans and leases, before reserves. Never add quarters"),
                (
                    "bad_loans_usd",
                    DoubleType(),
                    "Loans that are 90 days late or that earn no interest any more. Never add quarters",
                ),
                ("bad_loans_pct", DoubleType(), "The same as a share of loans, %"),
                (
                    "securities_usd",
                    DoubleType(),
                    "Bonds and other securities, as they stand in the books. Never add quarters",
                ),
                (
                    "hidden_loss_usd",
                    DoubleType(),
                    "What securities held to maturity lost in value and the books do not show. Below 0: a gain",
                ),
                ("hidden_loss_pct_of_equity", DoubleType(), "The same as a share of equity, %: at 100 nothing is left"),
                ("equity_usd", DoubleType(), "What belongs to the owners. Never add quarters"),
                ("equity_pct", DoubleType(), "Equity as a share of assets, %"),
                ("net_income_usd", DoubleType(), "Profit of the quarter alone, so quarters can be added up"),
                ("return_on_assets_pct", DoubleType(), "Profit of the quarter, by year, as a share of assets, %"),
                ("interest_margin_pct", DoubleType(), "Interest earned minus interest paid, by year, %"),
                ("employees", LongType(), "People, as full-time jobs"),
                ("offices", LongType(), "Offices in the United States"),
                ("deposits_change_1q_pct", DoubleType(), "Deposits compared with the quarter before, %"),
            ],
            key=2,
        ),
        "Insured banks by quarter, in dollars. Assets, deposits and equity are of the last day: add up banks, "
        f"never over quarters. Join dim_bank on bank_id. {CREDIT}; shares and changes are calculated here",
    ),
    FAILURE: (
        _schema(
            [*_FAILURE, ("loss_pct_of_assets", DoubleType(), "Cost to the insurance as a share of assets, %")], key=1
        ),
        f"Each bank that failed since 1934, or was helped to stay open: count only kind = 'failure' for failures. "
        f"{CREDIT}",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def _check(p: dict[str, Any]) -> None:
    if not FIRST_YEAR <= int(p["from_year"]) <= dt.date.today().year:
        raise ValueError(f"from_year must be from {FIRST_YEAR} to this year")


def quarters(from_year: int, last: str) -> list[str]:
    """The ends of quarters, as the FDIC writes them, up to the last one that it has."""
    every = [f"{y}{end}" for y in range(from_year, int(last[:4]) + 1) for end in ("0331", "0630", "0930", "1231")]
    return [q for q in every if q <= last]


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_us_banks", {"comment": f"Bronze: banks as delivered. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, _raw(cols), properties={"comment": f"As delivered. {CREDIT}"})
        for ident, cols in ((FINANCIALS, source.FINANCIALS), (BANKS_RAW, source.BANKS), (FAILURES_RAW, source.FAILURES))
    }
    url, now = get_settings().fdic_url.rstrip("/"), pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    loaded, props = 0, {"olh.run_id": ctx.run_id}

    def stamped(edition: str, rows: pa.Table) -> pa.Table:
        for name, value in (("edition", edition), ("_batch_id", ctx.run_id), ("_ingested_at", now)):
            rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
        return rows

    with source.client(transport) as http:
        edition, last = source.newest_quarter(http, url, wait_s)
        known = {
            r["quarter_end"]: r["edition"]
            for r in ctx.sql(
                f"SELECT quarter_end, any_value(edition) AS edition FROM {_t(FINANCIALS)} GROUP BY 1"  # noqa: S608
            ).to_pylist()
        }
        every = quarters(int(ctx.params["from_year"]), last)
        wanted = [q for q in every if q not in known or (q in every[-REVISED:] and known[q] != edition)]
        if wanted:
            ctx.log(f"Asking the FDIC for {len(wanted)} quarters up to {last}")
        parts = []
        for q in wanted:
            got, rows = source.fetch(http, url, "financials", source.FINANCIALS, f"REPDTE:{q} AND INSFDIC:1", wait_s)
            if not ctx.quality(FINANCIALS, f"{q} has banks", rows.num_rows > 0, rows.num_rows, "> 0"):
                raise DataQualityError(f"the FDIC has no banks for {q}")
            parts.append(stamped(got, rows))
        if parts:
            data, loaded = pa.concat_tables(parts), sum(p.num_rows for p in parts)
            again = [q for q in wanted if q in known]
            tbl = tables[FINANCIALS]
            if again:
                tbl.overwrite(conform(data, tbl), overwrite_filter=In("quarter_end", again), snapshot_properties=props)
            else:
                tbl.append(conform(data, tbl), snapshot_properties=props)
        for ident, dataset, cols in (
            (BANKS_RAW, "institutions", source.BANKS),
            (FAILURES_RAW, "failures", source.FAILURES),
        ):
            stored = f"SELECT any_value(edition) AS e, count(*) AS n FROM {_t(ident)}"  # noqa: S608
            before = ctx.sql(stored).to_pylist()[0]
            if before["e"] == source.edition(http, url, dataset, wait_s):
                continue
            got, rows = source.fetch(http, url, dataset, cols, wait_s=wait_s)
            enough = rows.num_rows > 0 and rows.num_rows >= 0.95 * before["n"]
            if not ctx.quality(ident, "no rows got lost", enough, rows.num_rows, f"about {before['n'] or 'any'}"):
                raise DataQualityError(f"the FDIC sent {rows.num_rows} {dataset}, and {before['n']} before")
            tables[ident].overwrite(conform(stamped(got, rows), tables[ident]), snapshot_properties=props)
            loaded += rows.num_rows
    if not loaded:
        ctx.log("These editions are loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="these editions are loaded already")
    ctx.lineage([SOURCE], list(tables))
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=f"{loaded} rows, {len(wanted)} quarters up to {last}")


def _codes(con: duckdb.DuckDBPyConnection) -> None:
    for name, codes in (("classes", CLASSES), ("regulators", REGULATORS), ("outcomes", OUTCOMES)):
        con.register(name, pa.table({"code": list(codes), "name": list(codes.values())}))
    con.register("no_states", pa.table({"code": list(NO_STATES), "kind": list(NO_STATES.values())}))


def _write(ctx: StepContext, ident: str, schema: Schema, comment: str, data: pa.Table) -> None:
    tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_us_banks", {"comment": f"Silver: checked banks, quarters, failures. {CREDIT}"})
    con = duckdb.connect()
    _codes(con)
    for name, ident in (("financials", FINANCIALS), ("banks", BANKS_RAW), ("failures", FAILURES_RAW)):
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))  # noqa: S608
    con.execute(f"CREATE TABLE quarters AS {SILVER_SQL}")
    con.execute(f"CREATE TABLE failed AS {FAILURES_SQL}")
    hidden = "raw_id, raw_period, reason"
    good = con.sql(
        f"SELECT * EXCLUDE ({hidden}, bank_name, city, state_code) FROM quarters "  # noqa: S608
        "WHERE reason IS NULL ORDER BY quarter_end, bank_id"
    ).to_arrow_table()
    failed = con.sql(f"SELECT * EXCLUDE ({hidden}) FROM failed WHERE reason IS NULL ORDER BY failed_on, failure_id")  # noqa: S608
    failed = failed.to_arrow_table()
    aside = "raw_id AS id, raw_period AS period, reason, _batch_id, _ingested_at"
    bad = con.sql(
        f"SELECT 'financials' AS dataset, {aside} FROM quarters WHERE reason IS NOT NULL "  # noqa: S608
        f"UNION ALL SELECT 'failures', {aside} FROM failed WHERE reason IS NOT NULL ORDER BY ALL"
    ).to_arrow_table()
    stamp = "any_value(_batch_id) AS _batch_id, max(_ingested_at) AS _ingested_at"
    banks = con.sql(
        f"SELECT * FROM ({BANKS_SQL}), (SELECT {stamp} FROM banks) ORDER BY bank_id"  # noqa: S608
    ).to_arrow_table()
    states = con.sql(f"{STATES_SQL} ORDER BY 1").to_arrow_table()
    n, checks = 0, []
    for ident, rows, dataset in ((QUARTERS, good, "financials"), (FAILURES, failed, "failures")):
        off = sum(d == dataset for d in bad["dataset"].to_pylist())
        n += rows.num_rows + off
        share = off < 0.05 * (rows.num_rows + off)
        checks.append(ctx.quality(ident, "less than 5% of the rows set aside", share, off, f"of {rows.num_rows + off}"))
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, QUARTERS, QUARTER_CONTRACT, good)
    validate(ctx, BANKS, BANK_CONTRACT, banks)
    validate(ctx, FAILURES, FAILURE_CONTRACT, failed)
    for ident, data in ((REJECTS, bad), (STATES, states), (BANKS, banks), (FAILURES, failed), (QUARTERS, good)):
        schema, comment = SILVER[ident]
        _write(ctx, ident, schema, f"{comment}. {CREDIT}", data)
    ctx.lineage([FINANCIALS, BANKS_RAW, FAILURES_RAW], list(SILVER))
    return StepOutcome(
        rows_in=n,
        rows_out=good.num_rows + failed.num_rows,
        message=f"{good.num_rows} bank quarters, {banks.num_rows} banks, {failed.num_rows} failures, "
        f"{bad.num_rows} set aside",
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_us_banks", {"comment": f"Gold: banks of the United States. {CREDIT}"})
    con = duckdb.connect()
    for name, ident in (("quarters", QUARTERS), ("banks", BANKS), ("states", STATES), ("failures", FAILURES)):
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))  # noqa: S608
    built = {
        DIM_STATE: con.sql("SELECT * FROM states ORDER BY state_code").to_arrow_table(),
        DIM_BANK: con.sql(f"{DIM_BANK_SQL} ORDER BY b.bank_id").to_arrow_table(),
        QUARTER: con.sql(f"{QUARTER_SQL} ORDER BY quarter_end, bank_id").to_arrow_table(),
        FAILURE: con.sql(f"{FAILURE_SQL} ORDER BY failed_on, failure_id").to_arrow_table(),
    }
    n, wrong, homeless, too_many = con.execute(CHECKS_SQL).fetchall()[0]
    lost = con.execute(
        "SELECT count(*) FROM failures WHERE (bank_id IS NOT NULL AND bank_id NOT IN (SELECT bank_id FROM banks)) "
        "OR state_code NOT IN (SELECT state_code FROM states)"
    ).fetchall()[0][0]
    no_state = sum(s is None for s in built[DIM_BANK]["state_name"].to_pylist())
    checks = [
        ctx.quality(
            QUARTER, "equity is the share of assets that the FDIC gives", n > 0 and not wrong, wrong, f"0 of {n}"
        ),
        ctx.quality(QUARTER, "every quarter has its bank", not homeless, homeless, 0),
        ctx.quality(QUARTER, "domestic deposits are part of all deposits", not too_many, too_many, 0),
        ctx.quality(FAILURE, "every failure has its bank and state", not lost, lost, 0),
        ctx.quality(DIM_BANK, "every bank has its state", not no_state, no_state, 0),
    ]
    if not all(checks):
        raise DataQualityError("the banks, their quarters and the FDIC's own figures do not fit together")
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without its bank in between.
    for ident, data in built.items():
        _write(ctx, ident, *GOLD[ident], data)
    ctx.lineage([QUARTERS, BANKS, STATES, FAILURES], list(built))
    return StepOutcome(
        rows_in=n,
        rows_out=built[QUARTER].num_rows + built[FAILURE].num_rows,
        snapshot_id=ctx.catalog.load_table(QUARTER).current_snapshot().snapshot_id,
        message=f"{built[DIM_BANK].num_rows} banks, {n} quarters of a bank, {built[FAILURE].num_rows} failures",
    )


pipeline = Pipeline(
    name="us_banks_medallion",
    title="US banks: Bronze → Silver → Gold",
    description="Loads every bank of the United States with its place, the figures of insured banks by quarter, and "
    "every bank failure since 1934, from the Federal Deposit Insurance Corporation, and builds dimensions of banks and "
    "states, deposits, bad loans, hidden losses and profit by quarter, and failures in Gold.",
    domain="banks",
    example="Which large US banks have the most uninsured deposits?",
    refresh=Refresh("30 8 * * 2"),
    params=[Param("from_year", "integer", 2015, f"First year of the figures. They begin in {FIRST_YEAR}")],
    validate=_check,
    joins=(
        Join(QUARTER, DIM_BANK, "bank_id"),
        Join(FAILURE, DIM_BANK, "bank_id"),
        Join(FAILURE, DIM_STATE, "state_code"),
        Join(DIM_BANK, DIM_STATE, "state_code"),
    ),
    topics=(
        "bank failure",
        "failed bank",
        "us bank",
        "american bank",
        "bank deposit",
        "uninsured deposit",
        "insured deposit",
        "deposit insurance",
        "fdic",
        "bad loan",
        "silicon valley bank",
        "jpmorgan",
        "wells fargo",
    ),
    steps=[
        Step(
            "ingest",
            "Ask for new and corrected quarters, the banks and the failures",
            ingest,
            [SOURCE],
            [FINANCIALS, BANKS_RAW, FAILURES_RAW],
        ),
        Step(
            "refine",
            "Check each row, turn thousands into dollars, set bad rows aside",
            refine,
            [FINANCIALS, BANKS_RAW, FAILURES_RAW],
            list(SILVER),
        ),
        Step(
            "build_gold",
            "Build the banks, the states, the quarters and the failures",
            build_gold,
            [QUARTERS, BANKS, STATES, FAILURES],
            [DIM_STATE, DIM_BANK, QUARTER, FAILURE],
        ),
    ],
)
