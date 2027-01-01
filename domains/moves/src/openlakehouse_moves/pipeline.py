"""Moves pipeline: who moves where in the USA by year, and incomes by county, from tax returns → Bronze → Silver → Gold
(ADR-0186).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_moves.county_in_raw`` and five more   the kept columns of each kind of file as text, a partition for each year
* ``slv_moves.county_flows``, ``state_flows``, ``state_groups``, ``county_incomes``   checked, with types and words
* ``gld_moves.dim_county``           the counties of the tax statistics
* ``gld_moves.fct_county_move``, ``fct_state_move``   how many people moved from one place to another in a year
* ``gld_moves.fct_county_year``, ``fct_state_year``   who came, left and stayed, and the income they took along
* ``gld_moves.fct_state_group_year``                  the same by age and income
* ``gld_moves.fct_county_income_year``, ``fct_county_income_class``   what people in a county earn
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

RAW = {kind: f"brz_moves.{kind}_raw" for kind in source.KINDS}
FLOWS, STATE_FLOWS = "slv_moves.county_flows", "slv_moves.state_flows"
GROUPS, INCOMES = "slv_moves.state_groups", "slv_moves.county_incomes"
COUNTY = "gld_moves.dim_county"
COUNTY_MOVE, STATE_MOVE = "gld_moves.fct_county_move", "gld_moves.fct_state_move"
COUNTY_YEAR, STATE_YEAR = "gld_moves.fct_county_year", "gld_moves.fct_state_year"
GROUP_YEAR = "gld_moves.fct_state_group_year"
INCOME_YEAR, INCOME_CLASS = "gld_moves.fct_county_income_year", "gld_moves.fct_county_income_class"
SOURCE = "https://www.irs.gov/pub/irs-soi"
CREDIT = "Source: Internal Revenue Service, Statistics of Income"
MAY_DIFFER = 0.01  # of the pairs of places, between the file of those who came and the file of those who left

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


BY_YEAR = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="part"))
_UNPIVOTED: list[Column] = [
    ("figure", _TEXT, "Name of the column in the source: who, what and the number of the age"),
    ("amount", _TEXT, "Its value"),
]
RAW_SCHEMAS = {
    RAW[kind]: _schema(
        [
            ("part", _TEXT, "Year of the file"),
            ("version", _TEXT, "When the file was changed"),
            *((ours, _TEXT, f"As delivered: {theirs}") for ours, theirs in details.columns.items()),
            *(_UNPIVOTED if kind == "groups" else []),
            *_META,
        ]
    )
    for kind, details in source.KINDS.items()
}

_CODE: Column = ("county_code", _TEXT, "Number of the county (FIPS), five digits. Joins to dim_county")
_STATE: Column = ("state_code", _TEXT, "State such as TX or DC. Joins to dim_state")
_YEAR: Column = (
    "year",
    _INT,
    "They moved between the tax returns filed in the year before and those filed in this one",
)
_TAX_YEAR: Column = ("year", _INT, "Year in which the money was earned")
_FIGURES: list[Column] = [
    ("returns", _LONG, "Tax returns, about the number of households"),
    ("people", _LONG, "People on these tax returns"),
    ("income_usd", _LONG, "Their adjusted gross income in the year before, US dollars, on the return after the move"),
]
_RANK: Column = ("income_rank", _INT, "To sort income_group: 1 is the lowest")
_AGE: Column = ("age_group", _TEXT, f"Age of the first person on the return: {', '.join(sql.AGES)}")
_INCOME: Column = ("income_group", _TEXT, f"Adjusted gross income in US dollars: {'; '.join(sql.INCOMES)}")
_WAY: Column = ("way", _TEXT, "came: into the place. left: out of it")
_OTHER: Column = ("other", _TEXT, "Where they came from or went: one place, a sum such as other states, or stayed")
_OTHER_NAME: Column = ("other_name", _TEXT, "Name as delivered")
_MONEY: list[Column] = [
    ("wages_usd", _LONG, "Wages and salaries, US dollars"),
    ("business_usd", _LONG, "Net income of a business or a freelance work, US dollars"),
    ("investments_usd", _LONG, "Taxable interest, dividends and net capital gains, US dollars"),
    ("social_security_usd", _LONG, "Taxable part of social security, US dollars"),
    ("unemployment_usd", _LONG, "Unemployment compensation, US dollars"),
]


def _balance(where: str, *more: Column) -> list[Column]:
    return [
        ("stayed_people", _LONG, "People who were in it in both years"),
        *more,
        ("came_people", _LONG, f"People who came from {where}. Without abroad"),
        ("left_people", _LONG, f"People who left for {where}. Without abroad"),
        ("net_people", _LONG, "came_people minus left_people. Below zero: more left than came"),
        ("net_pct", _NUM, "net_people, % of the people of the year before. Use this one to compare places and years"),
        ("came_from_abroad", _LONG, "People who came from another country or a US territory"),
        ("left_for_abroad", _LONG, "People who left for another country or a US territory"),
        ("came_income_usd", _LONG, "Income of those who came, US dollars"),
        ("left_income_usd", _LONG, "Income of those who left, US dollars"),
        ("net_income_usd", _LONG, "came_income_usd minus left_income_usd: income that the place won or lost by moves"),
        ("came_income_per_return", _LONG, "Mean income of a tax return that came, US dollars"),
        ("left_income_per_return", _LONG, "Mean income of a tax return that left, US dollars"),
        ("stayed_income_per_return", _LONG, "Mean income of a tax return that stayed, US dollars"),
    ]


SILVER: dict[str, tuple[Schema, str]] = {
    FLOWS: (
        _schema(
            [
                _YEAR,
                _WAY,
                _CODE,
                _STATE,
                _OTHER,
                ("other_county_code", _TEXT, "Number of the other county, if it is one"),
                ("other_state_code", _TEXT, "Its state"),
                _OTHER_NAME,
                *_FIGURES,
                *_META,
            ]
        ),
        "Who came to and left each county, by place on the other side. Empty figures: not told, to protect people",
    ),
    STATE_FLOWS: (
        _schema(
            [
                _YEAR,
                _WAY,
                _STATE,
                _OTHER,
                ("other_state_code", _TEXT, "The other state, if it is one"),
                _OTHER_NAME,
                *_FIGURES,
                *_META,
            ]
        ),
        "Who came to and left each state, by place on the other side",
    ),
    GROUPS: (
        _schema(
            [
                _YEAR,
                _STATE,
                ("state", _TEXT, "Name of the state"),
                ("income_rank", _INT, "1 is the lowest. 0: sum of all"),
                ("age_rank", _INT, "1 is the youngest. 0: sum of all"),
                _INCOME,
                _AGE,
                ("who", _TEXT, "stayed, moved within the state, came, left, or all"),
                *_FIGURES[:2],
                ("income_before_usd", _LONG, "Income on the return before the move, US dollars"),
                _FIGURES[2],
                *_META,
            ]
        ),
        "Who came to, left and stayed in each state by age and income, with the sums of the source",
    ),
    INCOMES: (
        _schema(
            [
                _TAX_YEAR,
                _CODE,
                _STATE,
                ("name", _TEXT, "Name of the county as delivered, cut after 20 letters"),
                _RANK,
                _INCOME,
                *_FIGURES,
                *_MONEY,
                *_META,
            ]
        ),
        "Tax returns, people and income of each county by income group, with the sum of each state (county 000)",
    ),
}
_METHOD = (
    "A move is a tax return with another address than the year before, so people without one are not in it. Moves jump "
    "in 2015 (few) and 2017 (many), most likely as the IRS handled returns in another way: compare places within a year"
)
_FEWER = "Only pairs with 20 tax returns or more are told, so their sum is less than fct_county_year"
_ON_RETURNS = "From tax returns by the address on them, in tens of returns. Incomes are not adjusted for prices"
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            COUNTY,
            [
                _CODE,
                ("county", _TEXT, "Name of the county"),
                _STATE,
                ("state", _TEXT, "Name of the state"),
                ("first_year", _INT, "First year in fct_county_year"),
                ("last_year", _INT, "Last year in fct_county_year"),
                ("is_current", _BOOL, "It still exists. Connecticut has regions in place of its counties since 2022"),
            ],
            1,
            "Counties of the tax statistics, with those that no longer exist",
            rules.COUNTY,
        ),
        (
            COUNTY_MOVE,
            [
                _YEAR,
                ("from_county", _TEXT, "Number of the county they left. Joins to dim_county on county_code"),
                ("to_county", _TEXT, "Number of the county they came to. Joins to dim_county on county_code"),
                ("from_state", _TEXT, "State they left"),
                ("to_state", _TEXT, "State they came to, which can be the same"),
                *_FIGURES,
            ],
            3,
            f"How many people moved from one US county to another in each year, and their income. {_FEWER}. {_METHOD}",
            rules.COUNTY_MOVE,
        ),
        (
            STATE_MOVE,
            [
                _YEAR,
                ("from_state", _TEXT, "State they left. Joins to dim_state on state_code"),
                ("to_state", _TEXT, "State they came to. Joins to dim_state on state_code"),
                *_FIGURES,
            ],
            3,
            f"How many people moved from one US state to another in each year, and their income. {_METHOD}",
            rules.STATE_MOVE,
        ),
        (
            COUNTY_YEAR,
            [
                _CODE,
                _YEAR,
                _STATE,
                *_balance(
                    "other counties",
                    ("came_from_other_states", _LONG, "Of came_people, those from another state"),
                    ("left_to_other_states", _LONG, "Of left_people, those to another state"),
                ),
            ],
            2,
            "People who came to, left and stayed in each US county by year, and the income they took along. Empty: not "
            f"told. {_METHOD}",
            rules.COUNTY_YEAR,
        ),
        (
            STATE_YEAR,
            [
                _STATE,
                _YEAR,
                *_balance(
                    "other states",
                    ("moved_within_state", _LONG, "People who moved to another county of the state. Empty before 2014"),
                ),
            ],
            2,
            "People who came to, left and stayed in each US state by year, and the income they took along. For which "
            f"state wins or loses people by moves. {_METHOD}",
            rules.STATE_YEAR,
        ),
        (
            GROUP_YEAR,
            [
                _STATE,
                _YEAR,
                _AGE,
                _INCOME,
                _RANK,
                ("came_returns", _LONG, "Tax returns that came from other states and abroad"),
                ("left_returns", _LONG, "Tax returns that left for other states and abroad"),
                ("came_people", _LONG, "People on the returns that came"),
                ("left_people", _LONG, "People on the returns that left"),
                ("net_people", _LONG, "came_people minus left_people"),
                ("came_income_usd", _LONG, "Income of those who came, US dollars"),
                ("left_income_usd", _LONG, "Income of those who left, US dollars"),
                ("moved_within_state", _LONG, "People who moved to another county of the state"),
                ("stayed_people", _LONG, "People who were in the same county in both years"),
            ],
            4,
            "Which age and income groups move into and out of each US state, by year. One row for each pair of age and "
            f"income, no totals. Without returns with a loss. {_METHOD}",
            rules.GROUP_YEAR,
        ),
        (
            INCOME_YEAR,
            [
                _CODE,
                _TAX_YEAR,
                _STATE,
                *_FIGURES[:2],
                ("income_usd", _LONG, "Adjusted gross income of all returns, US dollars"),
                ("income_per_return", _LONG, "Mean income of a return, US dollars. A few very rich move it a lot"),
                *_MONEY,
                ("returns_from_200k", _LONG, "Returns with an income of 200,000 US dollars or more"),
                ("from_200k_pct", _NUM, "returns_from_200k, % of returns"),
            ],
            2,
            f"Income of each US county and year, and what it is from: wages, business, investments. {_ON_RETURNS}",
            rules.INCOME_YEAR,
        ),
        (
            INCOME_CLASS,
            [
                _CODE,
                _TAX_YEAR,
                _STATE,
                ("income_group", _TEXT, f"{_INCOME[2]}; {sql.LOSS}"),
                ("income_rank", _INT, f"To sort income_group. 0: {sql.LOSS}"),
                *_FIGURES[:2],
                ("income_usd", _LONG, "Adjusted gross income of the group, US dollars"),
                *_MONEY,
            ],
            4,
            f"How incomes are spread in each US county and year: tax returns by income group. {_ON_RETURNS}",
            rules.INCOME_CLASS,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    first = int(params.get("first_year") or source.FIRST_YEAR)
    last = (today or dt.datetime.now(dt.UTC).date()).year - source.MAY_LACK
    if not source.FIRST_YEAR <= first <= last:
        raise ValueError(f"first_year must be a year from {source.FIRST_YEAR} to {last}")
    return first


def _years(ctx: StepContext, ident: str) -> dict[int, str]:
    """The version of the file of each year in a table of Bronze."""
    rows = ctx.sql(f"SELECT DISTINCT part, version FROM {_t(ident)} ORDER BY 1")  # noqa: S608
    return {int(r["part"]): r["version"] for r in rows.to_pylist()}


def _store(ctx: StepContext, ident: str, year: int, version: str, rows: pa.Table) -> None:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in {"part": str(year), "version": version, "_batch_id": ctx.run_id, "_ingested_at": now}.items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    tbl = ctx.catalog.load_table(ident)
    tbl.overwrite(
        conform(rows, tbl), overwrite_filter=EqualTo("part", str(year)), snapshot_properties={"olh.run_id": ctx.run_id}
    )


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
    ensure_namespace(ctx.catalog, "brz_moves", {"comment": f"Bronze: moves and incomes as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered, only the columns that are used here. {CREDIT}"}
    for ident, schema in RAW_SCHEMAS.items():
        ensure_table(ctx.catalog, ident, schema, BY_YEAR, properties=comment)
    url = get_settings().moves_url.rstrip("/")
    newest, loaded = (today or dt.datetime.now(dt.UTC).date()).year, 0
    known = {kind: _years(ctx, ident) for kind, ident in RAW.items()}

    # The moves of a year and its incomes come on different days. All files of one of them or none.
    groups = {"moves": source.MOVES, "incomes": source.INCOMES}
    lacking: dict[str, dict[int, str]] = {group: {} for group in groups}
    there: dict[str, list[int]] = {group: [] for group in groups}
    with source.client(transport) as http:
        for year in range(first_year(ctx.params, today), newest + 1):
            rows = 0
            for group, kinds in groups.items():
                try:
                    files = {kind: source.load(http, url, kind, year, known[kind].get(year), wait_s) for kind in kinds}
                except source.Missing as e:
                    ctx.log(str(e))
                    lacking[group][year] = str(e)
                    continue
                if lacking[group]:  # a hole: the source has a later year and not this one
                    raise source.Missing(f"{next(iter(lacking[group].values()))}, but those of {year} are there")
                there[group].append(year)
                for kind, file in files.items():
                    if file is not None:
                        _store(ctx, RAW[kind], year, file.version, file.rows)
                        rows += file.rows.num_rows
            if rows:
                ctx.log(f"{year}: {rows} rows")
            loaded += rows
    # The newest years come late, and a year that should be there by now is a warning: the older ones are still
    # right, and a recording of the source, as in the tests of a release, does not grow with the calendar (ADR-0260).
    due = newest - source.MAY_LACK
    for group, years in there.items():
        if not years:
            raise source.Missing(next(iter(lacking[group].values())))
        table = RAW[next(iter(groups[group]))]
        ctx.quality(
            table, f"the {group} of {due} are published", years[-1] >= due, years[-1], f">= {due}", warn_only=True
        )
    ctx.lineage([SOURCE], list(RAW.values()))
    message = f"{loaded} rows" if loaded else "no file has changed"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_moves", {"comment": f"Silver: checked moves and incomes. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        for ident, (schema, comment) in SILVER.items()
    }
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}

    def typed(kind: str, year: int, query: str) -> pa.Table:
        con = duckdb.connect()
        con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW[kind])} WHERE part = '{year}'"))  # noqa: S608
        return con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params=stamps,
        ).to_arrow_table()

    def check(ident: str, name: str, wrong: list[Any], says: str) -> None:
        # Within a transaction of the table, which is not committed if this stops.
        if not ctx.quality(ident, name, not wrong, wrong, "no year"):
            raise DataQualityError(f"{says}: {wrong}")

    def flows(place: str, ident: str, query: str) -> Iterable[pa.Table]:
        unknown, apart = [], []
        for year in _years(ctx, RAW[f"{place}_in"]):
            came, left = (
                typed(f"{place}_{name}", year, query.format(way=way)) for name, way in (("in", "came"), ("out", "left"))
            )
            both = pa.concat_tables([came, left])
            con = duckdb.connect()
            con.register("flows", both)
            if con.sql("SELECT count(*) FROM flows WHERE other IS NULL OR state_code IS NULL").fetchall() != [(0,)]:
                unknown.append(year)
            code = "county_code" if place == "county" else "state_code"
            ((pairs, differ),) = con.sql(
                "SELECT count(*), count(*) FILTER ((c.returns, c.people) IS DISTINCT FROM (l.returns, l.people)) "  # noqa: S608
                f"FROM flows c JOIN flows l ON c.way = 'came' AND l.way = 'left' AND c.{code} = l.other_{code} "
                f"AND c.other_{code} = l.{code} WHERE c.other = '{sql.PAIR}'"
            ).fetchall()
            if not pairs or differ > MAY_DIFFER * pairs:
                apart.append(year)
            yield both
        check(ident, "every row is of a known kind", unknown, "The source has places that this pipeline does not know")
        check(ident, "those who came are those who left", apart, "The files of those who came and who left differ")

    def groups() -> Iterable[pa.Table]:
        wrong = []
        for year in _years(ctx, RAW["groups"]):
            data = typed("groups", year, sql.GROUPS_SQL)
            con = duckdb.connect()
            con.register("groups", data)
            ((other,),) = con.sql(
                "SELECT count(*) FROM (SELECT sum(people) FILTER (age_rank > 0 AND income_rank > 0) AS parts, "
                "max(people) FILTER (age_rank = 0 AND income_rank = 0) AS total FROM groups GROUP BY state_code, who) "
                "WHERE parts IS DISTINCT FROM total"
            ).fetchall()
            if other:
                wrong.append(year)
            yield data
        check(GROUPS, "ages and incomes add up to the sum of the source", wrong, "Ages and incomes do not add up")

    def incomes() -> Iterable[pa.Table]:
        wrong = []
        for year in _years(ctx, RAW["incomes"]):
            data = typed("incomes", year, sql.COUNTY_INCOMES_SQL)
            con = duckdb.connect()
            con.register("incomes", data)
            ((other,),) = con.sql(
                "SELECT count(*) FROM (SELECT sum(income_usd) FILTER (county_code NOT LIKE '%000') AS parts, "
                "sum(income_usd) FILTER (county_code LIKE '%000') AS total FROM incomes GROUP BY state_code) "
                "WHERE coalesce(abs(parts - total) > 0.001 * total, true)"
            ).fetchall()
            if other:
                wrong.append(year)
            yield data
        check(INCOMES, "counties add up to their state", wrong, "The incomes of counties do not add up to their state")

    counts = {
        FLOWS: _rebuild(ctx, tables[FLOWS], flows("county", FLOWS, sql.COUNTY_FLOWS_SQL)),
        STATE_FLOWS: _rebuild(ctx, tables[STATE_FLOWS], flows("state", STATE_FLOWS, sql.STATE_FLOWS_SQL)),
        GROUPS: _rebuild(ctx, tables[GROUPS], groups()),
        INCOMES: _rebuild(ctx, tables[INCOMES], incomes()),
    }
    ctx.lineage(list(RAW.values()), list(SILVER))
    rows = sum(counts.values())
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{counts[FLOWS]} flows between counties")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_moves", {"comment": f"Gold: moves and incomes in the USA. {CREDIT}"})
    con = duckdb.connect()
    for name, ident in {"flows": FLOWS, "state_flows": STATE_FLOWS, "groups": GROUPS}.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    con.register(
        "incomes",
        ctx.sql(
            f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(INCOMES)} WHERE county_code NOT LIKE '%000'"  # noqa: S608
        ),
    )
    queries = {
        COUNTY: sql.COUNTY_SQL.format(flows="flows", groups="groups"),
        COUNTY_MOVE: sql.PAIRS_SQL.format(
            place="county", flows="flows", states="other_state_code AS from_state, state_code AS to_state,"
        ),
        STATE_MOVE: sql.PAIRS_SQL.format(place="state", flows="state_flows", states=""),
        COUNTY_YEAR: sql.places("county", "flows"),
        STATE_YEAR: sql.places("state", "state_flows"),
        GROUP_YEAR: sql.GROUP_YEAR_SQL.format(groups="groups"),
        INCOME_CLASS: sql.INCOME_CLASS_SQL.format(incomes="incomes"),
        INCOME_YEAR: sql.INCOME_YEAR_SQL.format(incomes="incomes"),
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
    moves, states = ready[COUNTY_MOVE].num_rows, ready[STATE_YEAR]
    return StepOutcome(
        rows_in=moves,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTY_MOVE).current_snapshot().snapshot_id,
        message=f"{moves} moves from county to county, to {max(states['year'].to_pylist())}",
    )


_DIM, _DIM_STATE = "gld_moves.dim_county", "gld_us_banks.dim_state"
pipeline = Pipeline(
    name="moves_medallion",
    title="US moves and incomes: Bronze → Silver → Gold",
    description="Loads how many people moved from each US county and state to each other one, year by year since 2012, "
    "with the income they took along, their age and income groups, and what people in each county earn from wages, "
    "business and investments, all from tax returns. Builds who came, left and stayed in Gold.",
    domain="moves",
    example="Which states lost the most people to other states?",
    refresh=Refresh("20 9 * * 4"),
    headlines=(
        Headline(
            "People that Florida won by moves in the USA",
            STATE_YEAR,
            "net_people",
            "year",
            "people",
            "state_code = 'FL'",
        ),
    ),
    joins=(
        Join(COUNTY_MOVE, _DIM, "from_county", "county_code"),
        Join(COUNTY_MOVE, _DIM, "to_county", "county_code"),
        Join(STATE_MOVE, _DIM_STATE, "from_state", "state_code"),
        Join(STATE_MOVE, _DIM_STATE, "to_state", "state_code"),
        Join(COUNTY_YEAR, _DIM, "county_code"),
        Join(STATE_YEAR, _DIM_STATE, "state_code"),
        Join(GROUP_YEAR, _DIM_STATE, "state_code"),
        Join(INCOME_YEAR, _DIM, "county_code"),
        Join(INCOME_CLASS, _DIM, "county_code"),
        Join(COUNTY_YEAR, "gld_us_counties.dim_county", "county_code"),
        Join(INCOME_YEAR, "gld_us_counties.dim_county", "county_code"),
    ),
    topics=(
        "people move",
        "people moved",
        "people moving",
        "move to",
        "moved to",
        "moving to",
        "moved from",
        "moving from",
        "moves between states",
        "moves between counties",
        "migration between states",
        "migration within the usa",
        "domestic migration",
        "net migration of states",
        "leave california",
        "leaving california",
        "leave new york",
        "leaving new york",
        "people to other states",
        "people from other states",
        "people to other counties",
        "lost people",
        "gained people",
        "lost the most people",
        "won the most people",
        "gained the most people",
        "tax returns",
        "adjusted gross income",
        "income by county",
        "rich counties",
        "richest counties",
        "high earners",
        "income groups",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First year to load, 2012 or later. Files that did not change are not loaded again",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], list(RAW.values())),
        Step(
            "refine",
            "Give types and words to the codes, compare those who came with those who left, and parts with their sums",
            refine,
            list(RAW.values()),
            list(SILVER),
        ),
        Step("build_gold", "Build moves, balances and incomes", build_gold, list(SILVER), list(GOLD)),
    ],
)
