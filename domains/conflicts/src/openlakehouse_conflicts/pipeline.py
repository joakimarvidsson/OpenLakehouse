"""Conflicts: every known event of war and organized violence since 1989 → Bronze → Silver → Gold (ADR-0215).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_conflicts.events_raw``          rows of the files as delivered, as text, without the headlines of news agencies
* ``slv_conflicts.events``              typed, one row for each event, with one code for each country
* ``gld_conflicts.dim_parties``         who fights whom, or who attacks civilians
* ``gld_conflicts.fct_event``           each event with day, place, parties and deaths
* ``gld_conflicts.fct_country_year``    events and deaths by country, year and kind
* ``gld_conflicts.fct_parties_year``    events and deaths by parties and year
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
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

RAW, EVENTS = "brz_conflicts.events_raw", "slv_conflicts.events"
PARTIES, EVENT, COUNTRY_YEAR, PARTIES_YEAR = (
    f"gld_conflicts.{name}" for name in ("dim_parties", "fct_event", "fct_country_year", "fct_parties_year")
)
SOURCE = "https://ucdp.uu.se/downloads/"
CREDIT = (
    "Source: Uppsala Conflict Data Program (UCDP), Georeferenced Event Dataset and Candidate Events, CC BY 4.0, "
    "changed: codes in words, and countries of today. Cite Davies, Pettersson and Öberg (2026), "
    "doi.org/10.1093/jopres/xjag046, and Sundberg and Melander (2013)"
)
KEPT = 0.95  # a new edition has at least this share of the events of the last one

Column = tuple[str, Any, str]
_TEXT, _INT, _BIG, _NUM, _YES, _DAY = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType(), DateType()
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


RAW_SCHEMA = _schema(
    [
        ("file", _TEXT, "Path of the file"),
        ("version", _TEXT, "Path of the file, and when it was written"),
        ("rank", _INT, "0: checked events. 1 and more: monthly files, the newest first"),
        *((name, _TEXT, "As delivered") for name in source.COLUMNS),
        *_META,
    ]
)
_ID: Column = ("event_id", _BIG, "Number of the event at UCDP")
_YEAR: Column = ("year", _INT, "Year of the event. The newest one is not complete")
_KIND: Column = (
    "kind",
    _TEXT,
    "war with a government (a government fights rebels or another government), between armed groups (without a "
    "government, such as gangs), or against civilians (by a government or a group that attacks them on purpose)",
)
_COUNTRY: list[Column] = [
    ("country_code", _TEXT, "ISO code of three letters of the country where it happened. Joins to dim_country"),
    (
        "country",
        _TEXT,
        "Country of today where it happened, such as Ukraine or DR Congo. Gaza and the West Bank are West Bank and "
        "Gaza. Not who did it",
    ),
]
_REGION: Column = ("region", _TEXT, "Africa, Americas, Asia, Europe or Middle East")
_PARTIES_ID: Column = ("parties_id", _INT, "Number of the two parties. Joins to dim_parties")
_PARTIES: Column = (
    "parties",
    _TEXT,
    "Both, such as Government of Ethiopia - TPLF, or Government of Rwanda - Civilians",
)
_PRELIMINARY: Column = (
    "is_preliminary",
    _YES,
    "From the monthly files of this year. Not checked in full, and numbers can still change much",
)
_EVENT: list[Column] = [
    _ID,
    ("date_start", _DAY, "First day. A report can cover months, so an event can be long"),
    ("date_end", _DAY, "Last day"),
    _YEAR,
    _KIND,
    *_COUNTRY,
    _REGION,
    (
        "country_at_source",
        _TEXT,
        "Country as UCDP counts it, by the state of that time: Gaza is Israel there, and South Sudan before 2011 Sudan",
    ),
    ("province", _TEXT, "First level inside the country"),
    ("district", _TEXT, "Second level"),
    ("place", _TEXT, "Place in words"),
    ("latitude", _NUM, "Degrees north. The middle of the area where only that is known"),
    ("longitude", _NUM, "Degrees east"),
    ("is_place_known", _YES, "The place is exact, or known within 25 km"),
    ("conflict_id", _INT, "Number of the conflict"),
    ("conflict", _TEXT, "What it is about, such as Ukraine: Government"),
    _PARTIES_ID,
    _PARTIES,
    ("side_a", _TEXT, "First party. The government in a war with one, or who attacks civilians"),
    ("side_b", _TEXT, "Second party, or Civilians"),
    ("deaths", _INT, "People killed, best estimate, all sides together. Only direct violence, not hunger or illness"),
    ("deaths_low", _INT, "Low estimate"),
    ("deaths_high", _INT, "High estimate"),
    ("deaths_side_a", _INT, "Of the deaths, those of side_a. Often not known, and then in deaths_unknown"),
    ("deaths_side_b", _INT, "Of the deaths, those of side_b"),
    ("deaths_civilians", _INT, "Of the deaths, those known as civilians. The real number is higher"),
    ("deaths_unknown", _INT, "Of the deaths, those where it is not known who they were"),
    ("sources", _INT, "Number of reports. -1: not told"),
    _PRELIMINARY,
]
_SUMS: list[Column] = [
    ("events", _BIG, "Number of events with at least one death"),
    ("deaths", _BIG, "People killed, best estimate. Only direct violence, not hunger or illness"),
    ("deaths_low", _BIG, "Low estimate"),
    ("deaths_high", _BIG, "High estimate"),
    ("deaths_civilians", _BIG, "Of the deaths, those known as civilians. The real number is higher"),
    _PRELIMINARY,
]
SILVER_SCHEMA = _schema([*_EVENT, *_META], key=1)
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            PARTIES,
            [
                ("parties_id", _INT, "Number of the two parties"),
                _PARTIES,
                ("conflict", _TEXT, "What it is about, such as Ukraine: Government"),
                _KIND,
                ("side_a", _TEXT, "First party. The government in a war with one, or who attacks civilians"),
                ("side_b", _TEXT, "Second party, or Civilians"),
                ("country", _TEXT, "Country with most of the events"),
                ("first_event", _DAY, "Day of the first event since 1989"),
                ("last_event", _DAY, "Day of the last event"),
                ("events", _BIG, "Events since 1989"),
                ("deaths", _BIG, "People killed in them, best estimate"),
            ],
            1,
            "Who fights whom in wars and conflicts since 1989, and who attacks civilians, with all deaths",
            rules.PARTIES,
        ),
        (
            EVENT,
            _EVENT,
            1,
            "Each known event of war and organized violence with at least one death since 1989, with day, place, "
            "parties and deaths. For totals by country use fct_country_year",
            rules.EVENT,
        ),
        (
            COUNTRY_YEAR,
            [*_COUNTRY, _REGION, _YEAR, _KIND, *_SUMS],
            0,
            "Deaths in war and organized violence by country and year since 1989, with a row for each kind. Add up the "
            "kinds. No row: no known event",
            rules.COUNTRY_YEAR,
        ),
        (
            PARTIES_YEAR,
            [_PARTIES_ID, _YEAR, _PARTIES, *_SUMS],
            2,
            "Deaths by year of each two parties that fight each other, or of civilians that a party attacks",
            rules.PARTIES_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def _stamped(ctx: StepContext, rows: pa.Table, **values: Any) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (values | {"_batch_id": ctx.run_id, "_ingested_at": now}).items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_conflicts", {"comment": f"Bronze: conflict events as delivered. {CREDIT}"})
    comment = f"As delivered, without the headlines of news agencies. {CREDIT}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": comment})
    known = {r["version"] for r in ctx.sql(f"SELECT DISTINCT version FROM {_t(RAW)}").to_pylist()}  # noqa: S608
    url, parts = get_settings().conflicts_url.rstrip("/"), []
    with source.client(transport) as http:
        files = source.newest(http, url, wait_s)
        if {f.version for f in files} == known:
            ctx.log("This edition is loaded already")
            return StepOutcome(rows_in=0, rows_out=0, message="no file has changed")
        for file in files:
            rows = source.load(http, url, file, wait_s)
            stamps = {"file": file.path, "version": file.version, "rank": file.rank}
            parts.append(conform(_stamped(ctx, rows, **stamps), tbl))
            ctx.log(f"{file.version}: {rows.num_rows} events")
    n = sum(p.num_rows for p in parts)
    tbl.overwrite(pa.concat_tables(parts), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [RAW])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} events of {len(files)} files")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_conflicts", {"comment": f"Silver: checked conflict events. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, EVENTS, SILVER_SCHEMA, properties={"comment": f"Events, typed. {CREDIT}"})
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(EVENTS)}").to_pylist()[0]["n"]  # noqa: S608
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW)}"))  # noqa: S608
    con.register("countries", pa.Table.from_pylist(source.countries()))
    con.register("provinces", pa.Table.from_pylist(source.provinces()))
    con.execute(f"CREATE TABLE events AS {sql.SILVER_SQL}")
    ((n, wrong, strangers),) = con.sql(
        "SELECT count(*), count(*) FILTER (event_id IS NULL OR date_start IS NULL OR date_end IS NULL OR kind IS NULL "
        "OR deaths IS NULL OR parties_id IS NULL), "
        "string_agg(DISTINCT country, ', ') FILTER (country_code IS NULL) FROM events"
    ).fetchall()
    checks = [
        ctx.quality(EVENTS, "a day, two parties, a kind and deaths", wrong <= 0.001 * n, wrong, "at most 0.1%"),
        ctx.quality(EVENTS, "each country has a code", not strangers, strangers, "none without"),
        ctx.quality(EVENTS, "no large part got lost", n >= KEPT * before, n, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{n} events, {wrong} of them not complete, {before} were there before, countries without a code: "
            f"{strangers or 'none'}"
        )
    rows = con.sql(
        "SELECT * FROM events WHERE event_id IS NOT NULL AND date_start IS NOT NULL AND date_end IS NOT NULL "
        "AND kind IS NOT NULL AND deaths IS NOT NULL AND parties_id IS NOT NULL ORDER BY date_start, event_id"
    ).to_arrow_table()
    tbl.overwrite(conform(_stamped(ctx, rows), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [EVENTS])
    return StepOutcome(rows_in=n, rows_out=rows.num_rows, message=f"{rows.num_rows} events")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_conflicts", {"comment": f"Gold: war and organized violence. {CREDIT}"})
    con = duckdb.connect()
    con.register("events", ctx.sql(f"SELECT * FROM {_t(EVENTS)}"))  # noqa: S608
    ready = {
        PARTIES: con.sql(sql.PARTIES_SQL).to_arrow_table(),
        EVENT: con.sql(sql.EVENT_SQL).to_arrow_table(),
        COUNTRY_YEAR: con.sql(sql.COUNTRY_YEAR_SQL).to_arrow_table(),
        PARTIES_YEAR: con.sql(sql.PARTIES_YEAR_SQL).to_arrow_table(),
    }
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([EVENTS], list(GOLD))
    ((n, last),) = con.sql("SELECT count(*), max(date_end) FROM events").fetchall()
    return StepOutcome(
        rows_in=n,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(EVENT).current_snapshot().snapshot_id,
        message=f"{n:,} events until {last}",
    )


_COUNTRY_DIM = "gld_countries.dim_country"
pipeline = Pipeline(
    name="conflicts_medallion",
    title="War and organized violence: Bronze → Silver → Gold",
    description="Loads every known event of war and organized violence since 1989 from the Uppsala Conflict Data "
    "Program, up to last month: day, place, who fought whom, and an estimate of the people killed. Builds totals by "
    "country, year and parties in Gold. Events of this year are preliminary.",
    domain="conflicts",
    example="In which countries did most people die in wars last year?",
    refresh=Refresh("40 10 * * 1"),
    joins=(
        Join(EVENT, PARTIES, "parties_id"),
        Join(PARTIES_YEAR, PARTIES, "parties_id"),
        Join(EVENT, _COUNTRY_DIM, "country_code"),
        Join(COUNTRY_YEAR, _COUNTRY_DIM, "country_code"),
    ),
    topics=("war", "wars", "armed conflict", "conflicts", "organized violence", "rebels", "civilians", "battle deaths"),
    steps=[
        Step("ingest", "Download the events when a file is new", ingest, [SOURCE], [RAW]),
        Step("refine", "Give types, words and country codes, and compare with last time", refine, [RAW], [EVENTS]),
        Step("build_gold", "Add up by country, parties and year", build_gold, [EVENTS], list(GOLD)),
    ],
)
