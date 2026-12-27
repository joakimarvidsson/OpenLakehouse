"""Elections medallion pipeline: the money in the campaigns for Congress and President of the USA → Bronze → Silver →
Gold (ADR-0176).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_elections.*_raw``                  the files as delivered, as text, one partition for each cycle
* ``slv_elections.candidates``, ``committees``, ``support``   checked and typed, one row for each cycle
* ``slv_elections.rejects``                payments that were not counted, by reason
* ``gld_elections.dim_candidate``, ``dim_committee``   who runs, and who raises and spends money
* ``gld_elections.fct_candidate_cycle``, ``fct_committee_cycle``   what each of them raised and spent
* ``gld_elections.fct_support_cycle``      which committee paid for or against which candidate
* ``gld_elections.fct_race_cycle``, ``fct_party_cycle``, ``fct_cycle``   the same by race, by party and as a whole
* ``gld_elections.fct_outside_month``      spending of outside groups by month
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
from pyiceberg.expressions import EqualTo
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

RAW = {kind: f"brz_elections.{kind}_raw" for kind in source.KINDS}
CANDIDATES, COMMITTEES = "slv_elections.candidates", "slv_elections.committees"
SUPPORT, REJECTS = "slv_elections.support", "slv_elections.rejects"
SOURCE = "https://www.fec.gov"
CREDIT = "Source: US Federal Election Commission"

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _BOOL, _DATE = (
    StringType(),
    IntegerType(),
    LongType(),
    DoubleType(),
    BooleanType(),
    DateType(),
)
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


BY_CYCLE = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="cycle"))
RAW_SCHEMAS = {
    kind: _schema(
        [
            ("cycle", _INT, "Year of the election that ends the two years"),
            ("version", _TEXT, "Changes when the file does"),
            *((column, _TEXT, "As delivered") for column in details.kept.split()),
            *_META,
        ]
    )
    for kind, details in source.KINDS.items()
}

_CYCLE: Column = ("cycle", _INT, "Even year of an election. The money is that of this year and the year before")
_CANDIDATE: Column = (
    "candidate_id",
    _TEXT,
    "Candidate for one office. Who runs for another office gets another id. Joins to dim_candidate",
)
_COMMITTEE: Column = ("committee_id", _TEXT, "Committee that raises or spends money. Joins to dim_committee")
_NAME: Column = ("candidate", _TEXT, "Family name first. After a slash the running mate")
_OFFICE: Column = ("office", _TEXT, "President, Senate or House")
_STATE: Column = ("state_code", _TEXT, "State such as TX. Empty for the President. Joins to dim_state")
_DISTRICT: Column = ("district", _TEXT, "District for the House, two digits. 00: the state has a single one")
_GROUP: Column = ("party_group", _TEXT, "Democratic, Republican or Other")
_MADE_UP: Column = (
    "is_made_up",
    _BOOL,
    "On the FEC's list of filings that nobody could confirm, some with billions of dollars that do not exist. "
    "Leave these out",
)
_THROUGH: Column = ("through_date", _DATE, "Last day of the newest report")
_FLOW: list[Column] = [
    ("receipts_usd", _NUM, "Money that came in, US dollars, with loans and transfers from other committees"),
    ("spending_usd", _NUM, "Money that went out, US dollars"),
    ("cash_usd", _NUM, "Left at the end"),
    ("debts_usd", _NUM, "Owed at the end"),
    ("from_people_usd", _NUM, "Gifts of people"),
]
_FROM: list[Column] = [
    ("from_pacs_usd", _NUM, "Gifts of PACs and other committees"),
    ("from_party_usd", _NUM, "Gifts of the party"),
    ("own_money_usd", _NUM, "Gifts and loans of the candidate"),
    ("transfers_usd", _NUM, "From committees that raise money for several, such as a victory fund"),
]
_OUTSIDE: list[Column] = [
    ("outside_for_usd", _NUM, "Spent for them by super PACs, parties and others, without asking the campaign"),
    ("outside_against_usd", _NUM, "Spent against them by the same, mostly advertising"),
]
_KIND: Column = (
    "kind",
    _TEXT,
    "super PAC (may take any amount, may not give to a campaign), hybrid PAC (both), PAC, party, joint fundraising "
    "(passes the money on), a campaign, and others",
)
_SUPPORT_KIND: Column = (
    "kind",
    _TEXT,
    f"{sql.GIFT} (money given to the campaign), {sql.FOR} and {sql.AGAINST} (outside spending), {sql.PARTY}, "
    f"{sql.TOLD_FOR} and {sql.TOLD_AGAINST} (companies and unions). Never add up {sql.FOR} and {sql.AGAINST} of a "
    "candidate as support",
)
_SILVER_CANDIDATE: list[Column] = [
    _CYCLE,
    _CANDIDATE,
    _NAME,
    ("party_code", _TEXT, "Party, code of the FEC"),
    _GROUP,
    _OFFICE,
    _STATE,
    _DISTRICT,
    ("standing", _TEXT, "incumbent, challenger or open seat"),
    ("election_year", _INT, "Year of the election they registered for"),
    ("is_running", _BOOL, "Runs in this cycle"),
    ("own_committee_id", _TEXT, "Main committee of the campaign"),
    ("basis", _TEXT, "Where the figures are from"),
    *_FLOW,
    *_FROM,
    _THROUGH,
    ("is_main", _BOOL, "Count this row"),
    _MADE_UP,
]
_SILVER_COMMITTEE: list[Column] = [
    _CYCLE,
    _COMMITTEE,
    ("committee", _TEXT, "Name"),
    _KIND,
    ("organization_kind", _TEXT, "Kind of the organization behind it"),
    ("organization", _TEXT, "Organization behind it"),
    ("party_code", _TEXT, "Party, code of the FEC"),
    _STATE,
    ("has_money", _BOOL, "In the summary of this cycle"),
    *_FLOW,
    ("given_usd", _NUM, "Given to other committees"),
    ("outside_usd", _NUM, "Spent for or against candidates"),
    _THROUGH,
    _MADE_UP,
]
SILVER: dict[str, tuple[Schema, str]] = {
    CANDIDATES: (_schema([*_SILVER_CANDIDATE, *_META]), "Candidates and the money of their campaigns, by cycle"),
    COMMITTEES: (_schema([*_SILVER_COMMITTEE, *_META]), "PACs, parties and other committees, by cycle"),
    SUPPORT: (
        _schema(
            [
                _CYCLE,
                _COMMITTEE,
                _CANDIDATE,
                _SUPPORT_KIND,
                ("day", _DATE, "Day. Empty: not named, or outside the cycle"),
                ("amount_usd", _NUM, "US dollars. Below zero: given back or corrected"),
                ("payments", _LONG, "Payments of that day"),
                *_META,
            ]
        ),
        "What committees paid for or against candidates, by day",
    ),
    REJECTS: (
        _schema(
            [
                _CYCLE,
                ("reason", _TEXT, "Why they were not counted"),
                ("code", _TEXT, "Kind of payment, code of the FEC"),
                ("payments", _LONG, "Number of payments"),
                ("amount_usd", _NUM, "Together, US dollars"),
                ("example_sub_id", _TEXT, "Number of one of them in brz_elections.support_raw"),
                *_META,
            ]
        ),
        "Payments that were not counted",
    ),
}
_OVER: Column = ("is_over", _BOOL, "The election is over. Do not compare a cycle that is not with a whole one")
_RACE_SUMS: list[Column] = [
    ("receipts_usd", _NUM, "Money that the campaigns raised, US dollars"),
    ("spending_usd", _NUM, "Money that the campaigns spent"),
    ("outside_for_usd", _NUM, "Spent by outside groups for candidates"),
    ("outside_against_usd", _NUM, "Spent by outside groups against candidates"),
    ("total_usd", _NUM, "Spent by campaigns and outside groups together"),
]
# Table: columns, how many of them are the key, comment, SQL, contract.
GOLD: dict[str, tuple[Schema, str, str, Any]] = {
    f"gld_elections.{name}": (_schema(columns, key), f"{comment}. {CREDIT}", query, contract)
    for name, columns, key, comment, query, contract in (
        (
            "dim_candidate",
            [
                _CANDIDATE,
                _NAME,
                ("party", _TEXT, "Party in the newest cycle"),
                _GROUP,
                _OFFICE,
                _STATE,
                _DISTRICT,
                ("first_cycle", _INT, "First cycle in these files, not before 2008"),
                ("last_cycle", _INT, "Newest cycle in these files"),
                ("last_election_year", _INT, "Newest election they registered for"),
                _MADE_UP,
            ],
            1,
            "Everyone who registered as candidate for the US Congress or as President since 2008. Join on candidate_id",
            sql.DIM_CANDIDATE_SQL,
            rules.CANDIDATE,
        ),
        (
            "dim_committee",
            [
                _COMMITTEE,
                ("committee", _TEXT, "Name in the newest cycle, capital letters"),
                _KIND,
                ("organization_kind", _TEXT, "Kind of the organization behind it, such as company or union"),
                ("organization", _TEXT, "Organization behind it"),
                ("party", _TEXT, "Party, if it has one"),
                ("state_code", _TEXT, "State of its address. Joins to dim_state"),
                ("first_cycle", _INT, "First cycle in these files, not before 2008"),
                ("last_cycle", _INT, "Newest cycle in these files"),
                _MADE_UP,
            ],
            1,
            "Committees that raise or spend money in US elections: PACs, super PACs, parties, campaigns. Join on "
            "committee_id",
            sql.DIM_COMMITTEE_SQL,
            rules.COMMITTEE,
        ),
        (
            "fct_candidate_cycle",
            [
                _CANDIDATE,
                _CYCLE,
                _NAME,
                _OFFICE,
                _STATE,
                _DISTRICT,
                _GROUP,
                ("standing", _TEXT, "incumbent, challenger or open seat"),
                ("is_running", _BOOL, "Runs in this cycle. A senator raises money in other cycles too"),
                *_FLOW,
                *_FROM,
                *_OUTSIDE,
                _THROUGH,
                (
                    "basis",
                    _TEXT,
                    f"{sql.SUMMARY}, or {sql.COMMITTEE}: the campaign became a PAC, and its figures have what the PAC "
                    "raised later too. Empty: no report, only outside spending",
                ),
                (
                    "is_main",
                    _BOOL,
                    "Always filter on it for sums and rankings of money. No: the same campaign has another id with "
                    "the same figures, such as Biden and Harris in 2024, or it is made up",
                ),
                _MADE_UP,
            ],
            2,
            "Money of each campaign by cycle: raised, spent, left, where it came from, and what outside groups spent. "
            "Filter on is_main",
            sql.CANDIDATE_CYCLE_SQL,
            rules.CANDIDATE_CYCLE,
        ),
        (
            "fct_committee_cycle",
            [
                _COMMITTEE,
                _CYCLE,
                ("committee", _TEXT, "Name"),
                _KIND,
                *_FLOW,
                ("given_usd", _NUM, "Given to other committees"),
                ("outside_usd", _NUM, "Spent for or against candidates without asking them, as the committee sums up"),
                _THROUGH,
                _MADE_UP,
            ],
            2,
            "Money of each PAC and party by cycle. Do not add up receipts_usd over committees: they give to each "
            "other, and ActBlue and WinRed only pass gifts on. The campaigns are in fct_candidate_cycle",
            sql.COMMITTEE_CYCLE_SQL,
            rules.COMMITTEE_CYCLE,
        ),
        (
            "fct_support_cycle",
            [
                _CYCLE,
                _COMMITTEE,
                _CANDIDATE,
                _SUPPORT_KIND,
                ("amount_usd", _NUM, "US dollars. Below zero: given back"),
                ("payments", _LONG, "Number of payments"),
            ],
            4,
            "Which committee paid for or against which candidate, by cycle. The last weeks before an election arrive "
            "months later than the summaries",
            sql.SUPPORT_CYCLE_SQL,
            rules.SUPPORT_CYCLE,
        ),
        (
            "fct_race_cycle",
            [
                _CYCLE,
                ("race", _TEXT, "President, Senate OH, House NY-17"),
                _OFFICE,
                _STATE,
                _DISTRICT,
                _OVER,
                ("candidates", _LONG, "Candidates with a report, those who lost a primary too"),
                *_RACE_SUMS,
            ],
            2,
            "Money in each race by cycle, only candidates who ran in it. Two elections for the Senate in one state and "
            "cycle are one race here, such as Georgia in 2020",
            sql.RACE_CYCLE_SQL,
            rules.RACE_CYCLE,
        ),
        (
            "fct_party_cycle",
            [
                _CYCLE,
                _OFFICE,
                _GROUP,
                _OVER,
                ("candidates_running", _LONG, "Candidates with a report who ran in the cycle"),
                *_RACE_SUMS,
                ("own_money_usd", _NUM, "Gifts and loans of the candidates to themselves"),
            ],
            3,
            "Money of all campaigns by cycle, office and party, without copies and made-up filings. Outside spending "
            "against a candidate stands at the party of that candidate",
            sql.PARTY_CYCLE_SQL,
            rules.PARTY_CYCLE,
        ),
        (
            "fct_cycle",
            [
                _CYCLE,
                _OVER,
                ("candidates_running", _LONG, "Candidates with a report who ran in the cycle"),
                ("receipts_usd", _NUM, "Raised by all campaigns, US dollars"),
                ("spending_usd", _NUM, "Spent by all campaigns"),
                ("house_receipts_usd", _NUM, "Raised by campaigns for the House"),
                ("senate_receipts_usd", _NUM, "Raised by campaigns for the Senate"),
                ("president_receipts_usd", _NUM, "Raised by campaigns for President. The election is every four years"),
                (
                    "outside_usd",
                    _NUM,
                    "Spent for or against candidates by PACs and parties without asking them, from "
                    "their own summaries. Complete earlier than the payments in the other tables",
                ),
            ],
            1,
            "Money in US elections as a whole, one row for each cycle, without copies and made-up filings",
            sql.CYCLE_SQL,
            rules.CYCLE,
        ),
        (
            "fct_outside_month",
            [
                ("month", _DATE, "First day of the month"),
                _CYCLE,
                _OFFICE,
                _GROUP,
                ("for_usd", _NUM, "Spent for candidates of the party"),
                ("against_usd", _NUM, "Spent against candidates of the party"),
            ],
            4,
            "What outside groups spent on candidates by month. About 2% have no day and are missing here. The newest "
            "two months are not complete",
            sql.OUTSIDE_MONTH_SQL,
            rules.OUTSIDE_MONTH,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def newest_cycle(today: dt.date) -> int:
    return today.year + today.year % 2


def first_cycle(params: dict[str, Any]) -> int:
    first = int(params.get("first_cycle") or source.FIRST_CYCLE)
    newest = newest_cycle(dt.datetime.now(dt.UTC).date())
    if first % 2 or not source.FIRST_CYCLE <= first <= newest:
        raise ValueError(f"first_cycle must be an even year from {source.FIRST_CYCLE} to {newest}")
    return first


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0, today: dt.date | None = None) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_elections", {"comment": f"Bronze: money in US elections as delivered. {CREDIT}"})
    now = dt.datetime.now(dt.UTC)
    newest, url, loaded = newest_cycle(today or now.date()), get_settings().elections_url.rstrip("/"), 0
    cycles = range(first_cycle(ctx.params), newest + 1, 2)
    with source.client(transport) as http:
        for kind, ident in RAW.items():
            comment = {"comment": f"As delivered, without people's addresses and employers. {CREDIT}"}
            tbl = ensure_table(ctx.catalog, ident, RAW_SCHEMAS[kind], BY_CYCLE, properties=comment)
            known = {
                r["cycle"]: r["version"]
                for r in ctx.sql(f"SELECT DISTINCT cycle, version FROM {_t(ident)}").to_pylist()  # noqa: S608
            }
            for cycle in (0,) if kind == source.FALSE_FILINGS else cycles:
                # The files of a new cycle appear some time after it has begun.
                file = source.fetch(http, url, kind, cycle, known.get(cycle), cycle == newest, wait_s)
                if file is None:
                    continue
                rows = file.rows
                if not rows.num_rows:
                    raise DataQualityError(f"The file {kind} of {cycle} is empty")
                stamps = {
                    "cycle": pa.scalar(cycle, pa.int32()),
                    "version": file.version,
                    "_batch_id": ctx.run_id,
                    "_ingested_at": pa.scalar(now, pa.timestamp("us", tz="UTC")),
                }
                for name, value in stamps.items():
                    rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
                tbl.overwrite(
                    conform(rows, tbl),
                    overwrite_filter=EqualTo("cycle", cycle),
                    snapshot_properties={"olh.run_id": ctx.run_id},
                )
                loaded += rows.num_rows
                ctx.log(f"{kind} {cycle or ''}: {rows.num_rows} rows")
    ctx.lineage([SOURCE], list(RAW.values()))
    message = f"{loaded} rows" if loaded else "no file has changed"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_elections", {"comment": f"Silver: checked money in US elections. {CREDIT}"})
    con = duckdb.connect()
    cycles = [r["cycle"] for r in ctx.sql(f"SELECT DISTINCT cycle FROM {_t(RAW['support'])} ORDER BY 1").to_pylist()]  # noqa: S608
    for kind, ident in RAW.items():
        rows = f"SELECT cycle, {', '.join(source.KINDS[kind].kept.split())} FROM {_t(ident)}"  # noqa: S608
        if kind != "support":
            con.register(f"{kind}_raw", ctx.sql(rows))
            continue
        for i, cycle in enumerate(cycles):
            con.register("support_raw", ctx.sql(f"{rows} WHERE cycle = {cycle}"))
            con.execute(f"{'INSERT INTO paid' if i else 'CREATE TABLE paid AS'} {sql.PAID_SQL}")
            con.unregister("support_raw")
    for kind, name, query in (
        ("TABLE", "candidates", sql.CANDIDATES_SQL),
        ("TABLE", "committees", sql.COMMITTEES_SQL),
        ("VIEW", "payments", sql.PAYMENTS_SQL),
        ("TABLE", "support", sql.SUPPORT_SQL),
        ("TABLE", "rejects", sql.REJECTS_SQL),
    ):
        con.execute(f"CREATE {kind} {name} AS {query}")
    ((total,),) = con.sql("SELECT count(*) FROM paid").fetchall()
    ((bad,),) = con.sql(
        f"SELECT coalesce(sum(payments), 0)::BIGINT FROM rejects WHERE reason NOT IN {sql.KNOWN_REASONS}"  # noqa: S608
    ).fetchall()
    if not ctx.quality(SUPPORT, "less than 2% set aside", bad < 0.02 * total, bad, f"of {total}"):
        raise DataQualityError(f"{bad} of {total} payments broke a rule")
    for name, ok, found, wanted in con.sql(sql.CHECK_SQL).fetchall():
        if not ctx.quality(SUPPORT if "outside" in name else CANDIDATES, name, bool(ok), found, wanted):
            raise DataQualityError(f"The files of the FEC do not fit together: {name} ({found}, {wanted})")
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}
    good = 0
    for ident, (schema, comment) in SILVER.items():
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        query = f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM {ident.split('.')[1]}"  # noqa: S608
        data = con.sql(query, params=stamps).to_arrow_table()
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        good += data.num_rows if ident != REJECTS else 0
    if bad:
        ctx.log(f"Left {bad} of {total} payments out, see {REJECTS}", "WARN")
    ctx.lineage(list(RAW.values()), list(SILVER))
    return StepOutcome(rows_in=total, rows_out=good, message=f"{total} payments read, {bad} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_elections", {"comment": f"Gold: money in US election campaigns. {CREDIT}"})
    con = duckdb.connect()
    for ident in (CANDIDATES, COMMITTEES, SUPPORT):
        con.register(ident.split(".")[1], ctx.sql(f"SELECT * FROM {_t(ident)}"))  # noqa: S608
    places = {name: name for name in ("candidates", "committees", "support", "dim_candidate")}
    places |= {name: f"fct_{name}" for name in ("candidate_cycle", "committee_cycle", "party_cycle")}
    ready = {}
    for ident, (_, _, query, contract) in GOLD.items():
        data = ready[ident] = con.sql(query.format_map(places)).to_arrow_table()
        validate(ctx, ident, contract, data)
        con.register(ident.split(".")[1], data)
    # Nothing is written before every table has passed. Candidates and committees go first, so that no figure is
    # without its name.
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([CANDIDATES, COMMITTEES, SUPPORT], list(GOLD))
    total = sum(data.num_rows for data in ready.values())
    people, committees = (ready[f"gld_elections.{name}"].num_rows for name in ("dim_candidate", "dim_committee"))
    return StepOutcome(
        rows_in=total,
        rows_out=total,
        snapshot_id=ctx.catalog.load_table("gld_elections.fct_candidate_cycle").current_snapshot().snapshot_id,
        message=f"{people} candidates, {committees} committees",
    )


def _joins() -> tuple[Join, ...]:
    return (
        *(
            Join(f"gld_elections.{t}", "gld_elections.dim_candidate", "candidate_id")
            for t in ("fct_candidate_cycle", "fct_support_cycle")
        ),
        *(
            Join(f"gld_elections.{t}", "gld_elections.dim_committee", "committee_id")
            for t in ("fct_committee_cycle", "fct_support_cycle")
        ),
        *(
            Join(f"gld_elections.{t}", "gld_us_banks.dim_state", "state_code")
            for t in ("dim_candidate", "dim_committee", "fct_candidate_cycle", "fct_race_cycle")
        ),
    )


pipeline = Pipeline(
    name="elections_medallion",
    title="US election campaign money: Bronze → Silver → Gold",
    description="Loads what every campaign for the US Congress and President raised and spent since 2008, what PACs, "
    "super PACs and parties have, and which paid for or against which candidate. Made-up filings are marked, and "
    "a campaign with two ids counts once. Private donors are not loaded.",
    domain="elections",
    example="Which Senate race cost the most?",
    refresh=Refresh("20 10 * * 1"),
    headlines=(
        Headline(
            "Raised by all campaigns for the US House, in the two years up to an election",
            "gld_elections.fct_cycle",
            "house_receipts_usd",
            "cycle",
            "USD",
            "is_over",
        ),
        Headline(
            "Spent by super PACs and other outside groups on US elections, in the two years up to one",
            "gld_elections.fct_cycle",
            "outside_usd",
            "cycle",
            "USD",
            "is_over",
        ),
    ),
    joins=_joins(),
    topics=(
        "campaign finance",
        "campaign money",
        "election spending",
        "super pac",
        "super pacs",
        "pac",
        "pacs",
        "political donations",
        "political parties",
        "senate race",
        "house race",
        "presidential campaign",
        "presidential election",
        "outside spending",
        "fundraising",
        "congress",
    ),
    params=[
        Param(
            "first_cycle",
            "integer",
            source.FIRST_CYCLE,
            "First election year to load, even, 2008 or later. Files that did not change are not loaded again",
        )
    ],
    validate=lambda p: (first_cycle(p), None)[1],
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], list(RAW.values())),
        Step(
            "refine",
            "Join candidates with their committees, mark made-up filings, check the totals",
            refine,
            list(RAW.values()),
            list(SILVER),
        ),
        Step(
            "build_gold",
            "Build candidates, committees and all figures",
            build_gold,
            [CANDIDATES, COMMITTEES, SUPPORT],
            list(GOLD),
        ),
    ],
)
