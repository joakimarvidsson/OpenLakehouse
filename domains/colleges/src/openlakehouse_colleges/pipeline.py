"""Colleges pipeline: colleges of the USA by year, what they cost, and what their graduates earn, from the College
Scorecard → Bronze → Silver → Gold (ADR-0187).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_colleges.college_raw``, ``program_raw``   the kept columns as text, a partition for each file
* ``slv_colleges.college``, ``program``   with types and words, hidden figures empty
* ``gld_colleges.dim_college``            each college since 1996 with its place, owner and degrees
* ``gld_colleges.dim_program``            what can be studied, with its field
* ``gld_colleges.fct_college``            the newest figure of each kind for each college that is open
* ``gld_colleges.fct_college_year``       students, prices, aid and success by college and school year
* ``gld_colleges.fct_college_program``    awards, debt and earnings of each program of a college
* ``gld_colleges.fct_usa_program``        what graduates of a program earn in the whole USA
* ``gld_colleges.fct_state_year``, ``fct_usa_year``   colleges together, by owner
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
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
from pyiceberg.expressions import AlwaysTrue, EqualTo
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import BooleanType, DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import rules, source
from . import transforms as sql

RAW_COLLEGE, RAW_PROGRAM = "brz_colleges.college_raw", "brz_colleges.program_raw"
COLLEGES, PROGRAMS = "slv_colleges.college", "slv_colleges.program"
DIM, DIM_PROGRAM = "gld_colleges.dim_college", "gld_colleges.dim_program"
NOW, YEAR = "gld_colleges.fct_college", "gld_colleges.fct_college_year"
COLLEGE_PROGRAM, USA_PROGRAM = "gld_colleges.fct_college_program", "gld_colleges.fct_usa_program"
STATE_YEAR, USA_YEAR = "gld_colleges.fct_state_year", "gld_colleges.fct_usa_year"
SOURCE = "https://collegescorecard.ed.gov/data/"
CREDIT = "Source: US Department of Education, College Scorecard"
MAY_SHRINK = 0.8  # The newest file has to have this share of the colleges of the last year, or it is not whole.

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _BOOL = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType()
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


BY_PART = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="part"))
RAW_SCHEMAS = {
    ident: _schema(
        [
            ("part", _TEXT, f"Year in which the school year of the file begins, or {sql.NEWEST}"),
            ("version", _TEXT, "Name of the archive and when it was changed"),
            *((ours, _TEXT, f"As delivered: {theirs}") for ours, theirs in columns.items()),
            *_META,
        ]
    )
    for ident, columns in ((RAW_COLLEGE, source.COLLEGE), (RAW_PROGRAM, source.PROGRAM))
}

_ID: Column = ("college_id", _TEXT, "Number of the college in the federal statistics (UNITID). Joins to dim_college")
_STATE: Column = ("state_code", _TEXT, "State such as TX, DC or a territory such as PR. Joins to dim_state")
_YEAR: Column = ("year", _INT, "Year in which the school year begins: 2024 is 2024 to 2025")
_OWNER: Column = ("owner", _TEXT, f"{'; '.join(sql.OWNERS.values())}")
_MAIN: Column = ("main_degree", _TEXT, f"Degree that it gives the most: {', '.join(sql.MAIN_DEGREES.values())}")
_PRICES = "US dollars of that year, not adjusted for inflation"
_FIGURES: list[Column] = [
    ("students", _LONG, "Undergraduate students in autumn who study for a degree or certificate"),
    ("graduate_students", _LONG, "Graduate students in autumn"),
    ("women_pct", _NUM, "Women, % of undergraduate students"),
    (
        "admission_pct",
        _NUM,
        "Applicants who were admitted, %. Low: hard to get in. Empty: takes everybody, or not told",
    ),
    ("sat_average", _LONG, "Average SAT score, or its equivalent, of those admitted. Highest possible: 1600"),
    ("tuition_in_state_usd", _LONG, f"Tuition and fees of a year for people of the state, {_PRICES}"),
    ("tuition_out_of_state_usd", _LONG, f"Tuition and fees of a year for people of other states, {_PRICES}"),
    ("tuition_revenue_per_student_usd", _LONG, "Tuition that the college takes in, less discounts, for each student"),
    ("cost_usd", _LONG, "Price before aid with housing, food and books. See price_is_for"),
    ("net_price_usd", _LONG, "What students with federal aid pay after grants, mean. Below zero: grants are more"),
    ("net_price_low_income_usd", _LONG, "The same for families with an income of up to 30,000 US dollars"),
    ("pell_pct", _NUM, "Undergraduates with a Pell grant, %: a measure of how many come from poor families"),
    ("loan_pct", _NUM, "Undergraduates with a federal student loan, %"),
    ("completion_pct", _NUM, "First-time full-time students who finished here within 1.5 times the normal time, %"),
    ("retention_pct", _NUM, "First-time full-time students who came back for the second year, %"),
    ("faculty_salary_usd", _LONG, "Mean salary of full-time faculty, 12 times the monthly one, US dollars"),
    ("endowment_usd", _LONG, "Endowment at the end of the fiscal year, US dollars"),
    ("median_debt_usd", _LONG, "Median federal debt from this college of those who finished, US dollars"),
]
_FOR: Column = (
    "price_is_for",
    _TEXT,
    f"cost_usd and net_price_usd are for {sql.A_YEAR} or for {sql.A_PROGRAM}. Do not mix them",
)
_EARNINGS: Column = (
    "earnings_10y_usd",
    _LONG,
    "Median earnings 10 years after they began, of those with federal aid who work and do not study, US dollars",
)
_PLACE: list[Column] = [
    ("latitude", _NUM, "Latitude. Empty for colleges that closed"),
    ("longitude", _NUM, "Longitude. Empty for colleges that closed"),
    ("place", _TEXT, "City, suburb, town or rural, and its size or distance"),
]
_KINDS: list[Column] = [
    _OWNER,
    _MAIN,
    ("highest_degree", _TEXT, f"Highest degree that it gives: {', '.join(sql.HIGHEST_DEGREES.values())}"),
    ("is_main_campus", _BOOL, "Main campus, not a branch"),
]
_FLAGS: list[Column] = [
    ("is_hbcu", _BOOL, "Historically Black college or university"),
    ("is_online_only", _BOOL, "Teaches only online"),
]
_PROGRAM: Column = ("program_code", _TEXT, "Code of the program (CIP), such as 11.07. Joins to dim_program")
_DEGREE: Column = ("degree", _TEXT, f"Level, not the subject, which is program: {', '.join(sql.LEVELS.values())}")
_SUBJECT: Column = ("program", _TEXT, "Subject of the degree, such as Computer Science")
_NAME: Column = ("college", _TEXT, "Name of the college")
_RANK: Column = ("degree_rank", _INT, "To sort degree")
_FIELD: Column = ("field", _TEXT, "Field such as Engineering or Health")
_AWARDS: Column = ("awards", _LONG, "Degrees and certificates given in the newest school year")
_WHOSE = "of graduates who had federal aid and work, US dollars of the year that the source names"
_PROGRAM_FIGURES: list[Column] = [
    _AWARDS,
    ("earnings_1y_usd", _LONG, f"Median earnings 1 year after the degree, {_WHOSE}"),
    ("earnings_4y_usd", _LONG, f"Median earnings 4 years after the degree, {_WHOSE}"),
    ("earners_4y", _LONG, "Graduates behind earnings_4y_usd"),
    ("median_debt_usd", _LONG, "Median federal debt from this college at the degree, US dollars"),
    ("monthly_payment_usd", _LONG, "What the median debt costs in a month over 10 years, US dollars"),
]

SILVER: dict[str, tuple[Schema, str]] = {
    COLLEGES: (
        _schema(
            [
                _ID,
                ("year", _INT, "Year of the file. Empty: the file with the newest figure of each kind"),
                ("name", _TEXT, "Name of the college"),
                ("city", _TEXT, "City"),
                _STATE,
                ("zip", _TEXT, "Postal code"),
                ("website", _TEXT, "Its website"),
                *_PLACE,
                *_KINDS,
                ("is_open", _BOOL, "It operates. Only told in the newest file"),
                *_FLAGS,
                *_FIGURES,
                _FOR,
                _EARNINGS,
                *_META,
            ]
        ),
        "Colleges by the year of the file. net_price_usd, pell_pct, loan_pct and completion_pct are those of the "
        "school year before; fct_college_year puts them where they belong",
    ),
    PROGRAMS: (
        _schema(
            [
                _ID,
                _PROGRAM,
                _DEGREE,
                _RANK,
                ("program", _TEXT, "Name of the program"),
                _FIELD,
                *_PROGRAM_FIGURES,
                ("usa_earnings_1y_usd", _LONG, "earnings_1y_usd of all colleges together"),
                ("usa_earnings_4y_usd", _LONG, "earnings_4y_usd of all colleges together"),
                ("usa_earnings_4y_low_usd", _LONG, "A quarter of them earns less"),
                ("usa_earnings_4y_high_usd", _LONG, "A quarter of them earns more"),
                ("usa_earners_4y", _LONG, "Graduates behind usa_earnings_4y_usd"),
                *_META,
            ]
        ),
        "What each college teaches, with awards, debt and earnings. Without colleges abroad",
    ),
}
_HIDDEN = "Empty: not told, or hidden by the source because few people are behind it"
_TOGETHER: list[Column] = [
    ("colleges", _LONG, "Number of colleges and career schools. Branches count"),
    ("students", _LONG, "Undergraduate students in autumn"),
    ("graduate_students", _LONG, "Graduate students in autumn"),
    ("tuition_in_state_usd", _LONG, f"Mean tuition and fees for people of the state, {_PRICES}"),
    ("tuition_out_of_state_usd", _LONG, f"Mean tuition and fees for people of other states, {_PRICES}"),
    ("cost_usd", _LONG, "Mean price of a year before aid, with housing, food and books, US dollars"),
    ("net_price_usd", _LONG, "Mean price of a year after grants, US dollars"),
    ("pell_pct", _NUM, "Undergraduates with a Pell grant, %"),
    ("loan_pct", _NUM, "Undergraduates with a federal student loan, %"),
    ("completion_pct", _NUM, "Students who finished within 1.5 times the normal time, %"),
]
_MEANS = "Means count each college by its students. Without years in which the source has no students (2000)"
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            DIM,
            [
                _ID,
                ("college", _TEXT, "Name of the college"),
                ("city", _TEXT, "City"),
                _STATE,
                ("zip", _TEXT, "Postal code"),
                ("website", _TEXT, "Its website"),
                *_PLACE,
                *_KINDS,
                *_FLAGS,
                ("is_open", _BOOL, "It operates today"),
                ("first_year", _INT, "First school year in the source, 1996 or later"),
                ("last_year", _INT, "Last school year in the source"),
            ],
            1,
            "Colleges, universities and career schools of the USA with students on federal aid, where they are, who "
            "owns them and which degrees they give, with those that closed since 1996",
            rules.COLLEGE,
        ),
        (
            DIM_PROGRAM,
            [_PROGRAM, ("program", _TEXT, "Name, such as Computer Science"), _FIELD],
            1,
            "What can be studied in the USA, by the codes of the Classification of Instructional Programs",
            rules.PROGRAM,
        ),
        (
            NOW,
            [
                _ID,
                _NAME,
                _STATE,
                _OWNER,
                _MAIN,
                *_FIGURES,
                _FOR,
                _EARNINGS,
                ("debt_to_earnings", _NUM, "median_debt_usd divided by earnings_10y_usd. Low is better"),
            ],
            1,
            "Each US college that is open with its newest figure of each kind: students, admission, price, aid, "
            f"success, debt and earnings. One row for each college. To compare colleges. {_HIDDEN}",
            rules.NOW,
        ),
        (
            YEAR,
            [_ID, _YEAR, _STATE, _OWNER, _MAIN, *_FIGURES, _FOR],
            2,
            "Each US college by school year since 1996: students, admission, tuition, price, aid and success. The "
            f"newest year has tuition only at first. Prices since 2008. {_HIDDEN}",
            rules.COLLEGE_YEAR,
        ),
        (
            COLLEGE_PROGRAM,
            [_ID, _PROGRAM, _DEGREE, _NAME, _SUBJECT, _RANK, _STATE, _FIELD, *_PROGRAM_FIGURES],
            3,
            "What each US college teaches, by program and degree: awards, and what graduates owe and earn. "
            f"{_HIDDEN}. Earnings are for all places of a college together",
            rules.COLLEGE_PROGRAM,
        ),
        (
            USA_PROGRAM,
            [
                _PROGRAM,
                _DEGREE,
                _SUBJECT,
                _RANK,
                _FIELD,
                ("colleges", _LONG, "Colleges that teach it"),
                _AWARDS,
                *_PROGRAM_FIGURES[1:3],
                ("earnings_4y_low_usd", _LONG, "A quarter of the graduates earns less 4 years after the degree"),
                ("earnings_4y_high_usd", _LONG, "A quarter of the graduates earns more 4 years after the degree"),
                _PROGRAM_FIGURES[3],
            ],
            2,
            "What graduates of each program and degree earn in the whole USA. For which majors or degrees pay the "
            f"most. {_HIDDEN}. Programs with few earners_4y vary by chance",
            rules.USA_PROGRAM,
        ),
        (
            STATE_YEAR,
            [_STATE, _OWNER, _YEAR, *_TOGETHER],
            3,
            f"Colleges of each US state by owner and school year: students, prices, aid and success. {_MEANS}",
            rules.STATE_YEAR,
        ),
        (
            USA_YEAR,
            [_OWNER, _MAIN, _YEAR, *_TOGETHER],
            3,
            "Colleges of the USA by owner, main degree and school year: students, prices, aid and success. For how "
            f"tuition rose. {_MEANS}",
            rules.USA_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    first = int(params.get("first_year") or source.FIRST_YEAR)
    last = (today or dt.datetime.now(dt.UTC).date()).year - 3
    if not source.FIRST_YEAR <= first <= last:
        raise ValueError(f"first_year must be a year from {source.FIRST_YEAR} to {last}")
    return first


def _parts(ctx: StepContext, ident: str) -> dict[str, str]:
    """The version of each part of a table of Bronze."""
    rows = ctx.sql(f"SELECT DISTINCT part, version FROM {_t(ident)} ORDER BY 1")  # noqa: S608
    return {r["part"]: r["version"] for r in rows.to_pylist()}


def _store(ctx: StepContext, ident: str, part: str, version: str, rows: pa.Table) -> int:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in {"part": part, "version": version, "_batch_id": ctx.run_id, "_ingested_at": now}.items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    tbl = ctx.catalog.load_table(ident)
    tbl.overwrite(
        conform(rows, tbl), overwrite_filter=EqualTo("part", part), snapshot_properties={"olh.run_id": ctx.run_id}
    )
    return rows.num_rows


def _rebuild(ctx: StepContext, tbl: Any, parts: Iterable[pa.Table]) -> int:
    """Replace the whole table in one commit, a part at a time: people see the old rows or the new ones, never a mix."""
    rows = 0
    done = {"olh.run_id": ctx.run_id}
    with tbl.transaction() as tx:
        if tbl.current_snapshot():
            tx.delete(AlwaysTrue(), snapshot_properties=done)
        for data in parts:
            tx.append(conform(data, tbl), snapshot_properties=done)
            rows += data.num_rows
    return rows


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0, today: dt.date | None = None) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_colleges", {"comment": f"Bronze: colleges as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered, only the columns that are used here. {CREDIT}"}
    for ident, schema in RAW_SCHEMAS.items():
        ensure_table(ctx.catalog, ident, schema, BY_PART, properties=comment)
    first, rows = first_year(ctx.params, today), 0
    have, programs = _parts(ctx, RAW_COLLEGE), _parts(ctx, RAW_PROGRAM)
    # The programs are stored last, so their version says that a load was complete.
    whole = programs.get(sql.NEWEST) if set(have.values()) == set(programs.values()) and str(first) in have else None
    with (
        source.client(transport) as http,
        source.edition(http, get_settings().colleges_url, whole, wait_s, programs.get(sql.NEWEST), ctx.log) as edition,
    ):
        if edition:
            files = {str(year): name for year, name in edition.years.items() if year >= first}
            if not files:
                raise source.SourceError(f"The source has no year since {first}")
            for part, name in (files | {sql.NEWEST: source.NEWEST}).items():
                rows += _store(
                    ctx, RAW_COLLEGE, part, edition.version, source.read(edition.archive, name, source.COLLEGE)
                )
            found = source.read(edition.archive, source.PROGRAMS, source.PROGRAM)
            rows += _store(ctx, RAW_PROGRAM, sql.NEWEST, edition.version, found)
            ctx.log(f"{edition.version}: school years {min(files)} to {max(files)}")
    ctx.lineage([SOURCE], [RAW_COLLEGE, RAW_PROGRAM])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{rows} rows" if rows else "the source has not changed")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_colleges", {"comment": f"Silver: colleges with types and words. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        for ident, (schema, comment) in SILVER.items()
    }
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}

    def typed(ident: str, part: str, query: str) -> pa.Table:
        con = duckdb.connect()
        con.register("raw", ctx.sql(f"SELECT * FROM {_t(ident)} WHERE part = '{part}'"))  # noqa: S608
        return con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params=stamps,
        ).to_arrow_table()

    def check(ident: str, name: str, passed: bool, observed: Any, expected: str) -> None:
        # Within a transaction of the table, which is not committed if this stops.
        if not ctx.quality(ident, name, passed, observed, expected):
            raise DataQualityError(f"{name}: {observed}, expected {expected}")

    def colleges() -> Iterable[pa.Table]:
        sizes = {}
        for part in _parts(ctx, RAW_COLLEGE):
            data = typed(RAW_COLLEGE, part, sql.COLLEGE_SQL)
            sizes[part] = data.num_rows
            yield data
        newest = sizes.pop(sql.NEWEST, 0)
        last = sizes[max(sizes)]
        check(
            COLLEGES,
            "the newest file has the colleges of the last year",
            newest >= MAY_SHRINK * last,
            newest,
            f"about {last}",
        )

    def programs() -> Iterable[pa.Table]:
        data = typed(RAW_PROGRAM, sql.NEWEST, sql.PROGRAM_SQL)
        con = duckdb.connect()
        con.register("programs", data)
        ((other,),) = con.sql(
            "SELECT count(*) FROM (SELECT 1 FROM programs GROUP BY program_code, degree "
            "HAVING count(DISTINCT usa_earnings_4y_usd) > 1 OR count(DISTINCT usa_earnings_1y_usd) > 1)"
        ).fetchall()
        check(PROGRAMS, "a program has one figure for the whole USA", other == 0, f"{other} with more", "none")
        yield data

    counts = {
        COLLEGES: _rebuild(ctx, tables[COLLEGES], colleges()),
        PROGRAMS: _rebuild(ctx, tables[PROGRAMS], programs()),
    }
    ctx.lineage([RAW_COLLEGE, RAW_PROGRAM], list(SILVER))
    rows = sum(counts.values())
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{counts[PROGRAMS]} programs of colleges")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_colleges", {"comment": f"Gold: colleges in the USA. {CREDIT}"})
    con = duckdb.connect()
    for name, ident in {"colleges": COLLEGES, "programs": PROGRAMS}.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    con.execute(f"CREATE TABLE dim_college AS {sql.DIM_COLLEGE_SQL}")
    con.execute(f"CREATE TABLE college_year AS {sql.YEAR_SQL}")
    ((lost,),) = con.sql(
        "SELECT count(DISTINCT college_id) FROM programs WHERE college_id NOT IN (SELECT college_id FROM dim_college)"
    ).fetchall()
    # Fewer years than all leave out colleges that closed before.
    if not ctx.quality(COLLEGE_PROGRAM, "every program is of a known college", lost == 0, f"{lost} without", "none"):
        raise DataQualityError(f"{lost} colleges have programs, but are not in the list of colleges")
    queries = {
        DIM: "FROM dim_college ORDER BY college_id",
        DIM_PROGRAM: sql.DIM_PROGRAM_SQL,
        NOW: sql.NOW_SQL,
        YEAR: "FROM college_year ORDER BY college_id, year",
        COLLEGE_PROGRAM: sql.COLLEGE_PROGRAM_SQL,
        USA_PROGRAM: sql.USA_PROGRAM_SQL,
        STATE_YEAR: sql.groups("state_code", "owner"),
        USA_YEAR: sql.groups("owner", "main_degree"),
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER), list(GOLD))
    colleges, last = ready[NOW].num_rows, max(ready[USA_YEAR]["year"].to_pylist())
    return StepOutcome(
        rows_in=ready[YEAR].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(NOW).current_snapshot().snapshot_id,
        message=f"{colleges} colleges that are open, students to autumn {last}",
    )


_DIM_STATE = "gld_us_banks.dim_state"
pipeline = Pipeline(
    name="colleges_medallion",
    title="US colleges: Bronze → Silver → Gold",
    description="Loads every college, university and career school of the USA since 1996 with its place, students, "
    "admission, tuition, price after grants, completion, debt and earnings, and for each program and degree what "
    "graduates owe and earn, from the College Scorecard. Builds colleges, programs, states and years in Gold.",
    domain="colleges",
    example="Which bachelor's degrees pay the most four years later?",
    refresh=Refresh("30 9 * * 4"),
    headlines=(
        Headline(
            "Tuition of a public college with bachelor's degrees in the USA",
            USA_YEAR,
            "tuition_in_state_usd",
            "year",
            "USD",
            "owner = 'public' AND main_degree = 'bachelor'",
        ),
    ),
    joins=(
        Join(NOW, DIM, "college_id"),
        Join(YEAR, DIM, "college_id"),
        Join(COLLEGE_PROGRAM, DIM, "college_id"),
        Join(COLLEGE_PROGRAM, DIM_PROGRAM, "program_code"),
        Join(USA_PROGRAM, DIM_PROGRAM, "program_code"),
        Join(DIM, _DIM_STATE, "state_code"),
        Join(STATE_YEAR, _DIM_STATE, "state_code"),
    ),
    topics=(
        "college",
        "colleges",
        "university",
        "universities",
        "career school",
        "tuition",
        "student debt",
        "student loan",
        "student loans",
        "pell grant",
        "admission rate",
        "acceptance rate",
        "graduation rate",
        "college majors",
        "majors pay",
        "which major",
        "bachelor's degree",
        "bachelor's degrees",
        "master's degree",
        "field of study",
        "graduates earn",
        "earnings of graduates",
        "sat score",
        "sat scores",
        "endowment",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First school year to load, 1996 or later. The download has all of them, so fewer save only space",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download the archive if it changed", ingest, [SOURCE], [RAW_COLLEGE, RAW_PROGRAM]),
        Step(
            "refine",
            "Give types and words to the codes, and leave hidden figures empty",
            refine,
            [RAW_COLLEGE, RAW_PROGRAM],
            list(SILVER),
        ),
        Step("build_gold", "Build colleges, programs, states and years", build_gold, list(SILVER), list(GOLD)),
    ],
)
