"""Refugees: people who fled, where from and where to, since 1951 → Bronze → Silver → Gold (ADR-0217).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_refugees.population_raw``, ``applications_raw``, ``decisions_raw``, ``solutions_raw``   as delivered, as text
* ``slv_refugees.origin_asylum_year``   typed, one row for each year, country of origin and country of asylum
* ``gld_refugees.fct_origin_asylum``    who fled from where to where, and what became of their requests for asylum
* ``gld_refugees.fct_country_year``     each country and year: who fled from it, whom it hosts, who is displaced inside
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

RAW = {name: f"brz_refugees.{name}_raw" for name in source.LISTS}
PAIRS = "slv_refugees.origin_asylum_year"
PAIR, COUNTRY_YEAR = "gld_refugees.fct_origin_asylum", "gld_refugees.fct_country_year"
SOURCE = "https://www.unhcr.org/refugee-statistics/"
CREDIT = (
    "Source: UNHCR Refugee Population Statistics Database, CC BY 4.0, unhcr.org/terms-use-datasets, changed: lists "
    "put together, short names of countries. Not endorsed by UNHCR"
)
KEPT = 0.95  # a new edition has at least this share of the rows of the last one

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


RAW_SCHEMA = {
    name: _schema(
        [
            ("edition", _TEXT, "Fingerprint of the rows of the list"),
            *((column, _TEXT, "As delivered") for column in wanted.columns.values()),
            *_META,
        ]
    )
    for name, wanted in source.LISTS.items()
}

_YEAR: Column = ("year", _INT, "Year")
_AS_OF: list[Column] = [
    (
        "as_of_date",
        _DAY,
        "Day on which people were counted: 31 December, or 30 June for the newest year until its end is published",
    ),
    (
        "is_complete",
        _YES,
        "False: only the first half of the year is known. Counts of people are then of 30 June, and applications, "
        "decisions and returns are those of six months, so do not compare them with a whole year",
    ),
]
_STOCK = "at that day. The same people are counted again each year, so take one year and never add years"
_FLED = f"Refugees, asylum seekers and others in need of protection together, {_STOCK}"
_OTHERS = (
    "People who fled abroad and need protection but are neither refugees nor asylum seekers, mostly from Venezuela. "
    "Counted since 2018, at that day. Take one year and never add years"
)
_PAIR: list[Column] = [
    (
        "origin_code",
        _TEXT,
        "ISO code of three letters of the country that people fled from. Joins to dim_country. Empty for stateless "
        "people and those whose origin is not known",
    ),
    (
        "origin",
        _TEXT,
        "Country that people fled from, such as Syria, not the one that hosts them. Stateless and Not known are not "
        "countries",
    ),
    ("host_code", _TEXT, "ISO code of the country that hosts them. Joins to dim_country"),
    ("host", _TEXT, "Country that hosts them, such as Germany"),
]
_DECIDED: list[Column] = [
    ("recognized", _BIG, "Decisions in the year that someone is a refugee"),
    ("other_protection", _BIG, "Decisions in the year to protect someone in another way"),
    ("rejected", _BIG, "Requests that were refused in the year, at any stage"),
    ("closed", _BIG, "Requests that ended without a decision, for example because the person left"),
    ("decisions", _BIG, "All decisions of the year since 2000, also on appeals"),
]
_RATE: Column = (
    "protection_rate_pct",
    _NUM,
    "Of 100 decisions on the matter itself, how many gave protection: (recognized + other_protection) / (those + "
    "rejected). Do not average it",
)
SILVER_SCHEMA = _schema(
    [
        _YEAR,
        ("origin_unhcr", _TEXT, "Code of the origin at UNHCR"),
        ("asylum_unhcr", _TEXT, "Code of the country of asylum at UNHCR"),
        *_PAIR,
        ("origin_continent", _TEXT, "Continent of the origin"),
        ("asylum_continent", _TEXT, "Continent of the country of asylum"),
        *_AS_OF,
        ("refugees", _BIG, "Refugees under the mandate of UNHCR"),
        ("asylum_seekers", _BIG, "People whose request for asylum is not decided"),
        ("others_in_need", _BIG, _OTHERS),
        ("displaced_inside", _BIG, "People displaced in their own country whom UNHCR helps"),
        ("stateless", _BIG, "People whom no country sees as its citizens"),
        ("others_of_concern", _BIG, "Others whom UNHCR helps"),
        ("host_community", _BIG, "People around them whom UNHCR helps"),
        ("returned_refugees", _BIG, "Refugees who went home in the year"),
        ("returned_inside", _BIG, "Displaced people who went home in the year"),
        ("resettled", _BIG, "Refugees whom the country took in from another country of asylum in the year"),
        ("naturalised", _BIG, "Refugees who became citizens in the year"),
        ("new_applications", _BIG, "New requests for asylum in the year"),
        ("later_applications", _BIG, "Repeated requests, appeals and reviews in the year"),
        *_DECIDED,
        ("counts_cases", _YES, "Some applications or decisions are counted as cases, which can be whole families"),
        *_META,
    ],
    key=3,
)
# Table: columns, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    PAIR: (
        _schema(
            [
                _YEAR,
                *_AS_OF,
                *_PAIR,
                ("people_fled", _BIG, _FLED),
                ("refugees", _BIG, f"Of these, refugees, {_STOCK}"),
                ("asylum_seekers", _BIG, f"Of these, people who wait for a decision on asylum, {_STOCK}"),
                ("others_in_need", _BIG, f"Of these, others. {_OTHERS}"),
                ("returned_refugees", _BIG, "Refugees who went home from the country of asylum in the year"),
                ("resettled", _BIG, "Refugees whom the country took in from another country of asylum in the year"),
                ("naturalised", _BIG, "Refugees who became citizens of the country in the year"),
                ("new_applications", _BIG, "New requests for asylum in the year. Since 2006"),
                (
                    "later_applications",
                    _BIG,
                    "Repeated requests, appeals and reviews in the year: mostly people counted before. Since 2006",
                ),
                *_DECIDED,
                (_RATE[0], _RATE[1], f"{_RATE[2]}. Empty below 100 decisions"),
                ("counts_cases", _YES, "Some requests or decisions are counted as cases, which can be families"),
            ],
        ),
        "Who fled from which country to which since 1951, and what became of the requests for asylum. Without people "
        "displaced inside their country, who are in fct_country_year, and without 6 million Palestine refugees whom "
        f"UNRWA counts. {CREDIT}",
        rules.PAIR,
    ),
    COUNTRY_YEAR: (
        _schema(
            [
                ("country_code", _TEXT, "ISO code of three letters. Joins to dim_country"),
                _YEAR,
                ("country", _TEXT, "Country, such as Ukraine"),
                (
                    "continent",
                    _TEXT,
                    "Africa, Asia, Europe, Latin America and the Caribbean, Northern America, Oceania",
                ),
                *_AS_OF,
                ("fled_from", _BIG, f"People who fled from this country and live abroad. {_FLED}"),
                ("refugees_from", _BIG, f"Of fled_from, refugees, {_STOCK}"),
                ("asylum_seekers_from", _BIG, f"Of fled_from, people who wait for a decision on asylum, {_STOCK}"),
                ("others_in_need_from", _BIG, f"Of fled_from, others. {_OTHERS}"),
                ("fled_from_change_1y", _BIG, "fled_from compared with the year before. Below zero: fewer"),
                (
                    "most_fled_to",
                    _TEXT,
                    "Country to which most of fled_from went, a name for each row. Not to group by",
                ),
                (
                    "displaced_inside",
                    _BIG,
                    f"People who had to leave their home and are still in this country, as far as UNHCR helps them, "
                    f"{_STOCK}",
                ),
                ("hosted", _BIG, f"People from elsewhere who found refuge in this country. {_FLED}"),
                ("refugees_hosted", _BIG, f"Of hosted, refugees, {_STOCK}"),
                ("asylum_seekers_hosted", _BIG, f"Of hosted, people who wait for a decision on asylum, {_STOCK}"),
                ("others_in_need_hosted", _BIG, f"Of hosted, others. {_OTHERS}"),
                ("hosted_change_1y", _BIG, "hosted compared with the year before. Below zero: fewer"),
                (
                    "most_came_from",
                    _TEXT,
                    "Country that most of hosted fled from, a name for each row. Not to group by",
                ),
                ("stateless", _BIG, f"People in this country whom no country sees as its citizens, {_STOCK}"),
                ("returned_refugees", _BIG, "Refugees who came home to this country in the year"),
                ("returned_inside", _BIG, "People displaced inside this country who went home in the year"),
                ("resettled_here", _BIG, "Refugees whom this country took in from a country of asylum in the year"),
                ("naturalised_here", _BIG, "Refugees who became citizens of this country in the year"),
                ("new_applications_from", _BIG, "New requests for asylum anywhere by people from it. Since 2006"),
                ("new_applications_here", _BIG, "New requests for asylum in this country in the year. Since 2006"),
                (
                    "decisions_here",
                    _BIG,
                    "Decisions on asylum in this country in the year, also on appeals. Since 2000",
                ),
                _RATE,
            ],
            key=2,
        ),
        "Refugees and displaced people of each country and year since 1951: who fled from it, whom it hosts, and who "
        f"is displaced inside it. Without 6 million Palestine refugees whom UNRWA counts. {CREDIT}",
        rules.COUNTRY_YEAR,
    ),
}


# ---------------------------------------------------------------------------------------------- helpers
def _stamped(ctx: StepContext, rows: pa.Table, **values: Any) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (values | {"_batch_id": ctx.run_id, "_ingested_at": now}).items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def last_complete(today: dt.date) -> int:
    """The end of a year is published in the middle of June of the next one, and its first half in autumn. In the days
    before July a year that is complete may still be called not complete."""
    return today.year - (1 if today.month >= 7 else 2)


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_refugees", {"comment": f"Bronze: refugee statistics as delivered. {CREDIT}"})
    url, n, new = get_settings().refugees_url.rstrip("/"), 0, []
    with source.client(transport) as http:
        loaded = {name: source.load(http, url, name, dt.date.today().year, wait_s) for name in source.LISTS}
    for name, (edition, rows) in loaded.items():
        comment = f"The list {source.LISTS[name].path} as delivered. {CREDIT}"
        tbl = ensure_table(ctx.catalog, RAW[name], RAW_SCHEMA[name], properties={"comment": comment})
        known = ctx.sql(f"SELECT DISTINCT edition FROM {_t(RAW[name])}").to_pylist()  # noqa: S608
        if [r["edition"] for r in known] == [edition]:
            continue
        tbl.overwrite(
            conform(_stamped(ctx, rows, edition=edition), tbl), snapshot_properties={"olh.run_id": ctx.run_id}
        )
        ctx.log(f"{name}: {rows.num_rows} rows")
        n, new = n + rows.num_rows, [*new, name]
    ctx.lineage([SOURCE], list(RAW.values()))
    return StepOutcome(rows_in=n, rows_out=n, message=f"new: {', '.join(new)}" if new else "no list has changed")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_refugees", {"comment": f"Silver: refugee statistics, typed. {CREDIT}"})
    comment = f"The four lists together, by year, origin and country of asylum. {CREDIT}"
    tbl = ensure_table(ctx.catalog, PAIRS, SILVER_SCHEMA, properties={"comment": comment})
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(PAIRS)}").to_pylist()[0]["n"]  # noqa: S608
    con = duckdb.connect()
    for name, ident in RAW.items():
        con.register(f"raw_{name}", ctx.sql(f"SELECT * FROM {_t(ident)}"))  # noqa: S608
    con.register("countries", pa.Table.from_pylist(source.countries()))
    con.execute(f"CREATE TABLE pairs AS {sql.SILVER_SQL}", {"last_complete": last_complete(dt.date.today())})
    ((n, strangers, refugees),) = con.sql(
        "SELECT count(*), (SELECT string_agg(DISTINCT code, ', ') FROM (SELECT origin_unhcr AS code FROM pairs "
        "WHERE origin IS NULL UNION SELECT asylum_unhcr FROM pairs WHERE host IS NULL)), "
        "sum(refugees) - (SELECT sum(refugees::BIGINT) FROM raw_population) FROM pairs"
    ).fetchall()
    checks = [
        ctx.quality(PAIRS, "each country is known", not strangers, strangers, "none that is new"),
        ctx.quality(PAIRS, "no refugee got lost", refugees == 0, refugees, 0),
        ctx.quality(PAIRS, "no large part got lost", n >= KEPT * before, n, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{n} rows, {before} were there before, {refugees} refugees more than in the list, countries that have no "
            f"name here: {strangers or 'none'}"
        )
    rows = con.sql("SELECT * FROM pairs").to_arrow_table()
    tbl.overwrite(conform(_stamped(ctx, rows), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(RAW.values()), [PAIRS])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} rows")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_refugees", {"comment": f"Gold: refugees and asylum. {CREDIT}"})
    con = duckdb.connect()
    con.register("pairs", ctx.sql(f"SELECT * FROM {_t(PAIRS)}"))  # noqa: S608
    con.register("countries", pa.Table.from_pylist(source.countries()))
    ready = {
        PAIR: con.sql(sql.PAIR_SQL).to_arrow_table(),
        COUNTRY_YEAR: con.sql(sql.COUNTRY_SQL).to_arrow_table(),
    }
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([PAIRS], list(GOLD))
    ((day, people),) = con.sql(
        "SELECT as_of_date, sum(refugees + asylum_seekers + coalesce(others_in_need, 0)) FROM pairs "
        "GROUP BY 1 ORDER BY 1 DESC LIMIT 1"
    ).fetchall()
    return StepOutcome(
        rows_in=ready[PAIR].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTRY_YEAR).current_snapshot().snapshot_id,
        message=f"{int(people):,} people had fled abroad on {day}",
    )


_COUNTRY_DIM = "gld_countries.dim_country"
pipeline = Pipeline(
    name="refugees_medallion",
    title="Refugees and asylum: Bronze → Silver → Gold",
    description="Loads the figures of the UN Refugee Agency since 1951: how many people fled from which country to "
    "which, how many are displaced inside their own, who went home, and how requests for asylum were decided. Builds "
    "a row for each country and year in Gold. The newest year is that of its first half until June.",
    domain="refugees",
    example="Which countries host the most refugees?",
    refresh=Refresh("50 10 * * 1"),
    joins=(
        Join(COUNTRY_YEAR, _COUNTRY_DIM, "country_code"),
        Join(PAIR, _COUNTRY_DIM, "origin_code", "country_code"),
        Join(PAIR, _COUNTRY_DIM, "host_code", "country_code"),
    ),
    topics=("refugees", "refugee", "asylum", "asylum seekers", "fled", "displaced", "displacement", "stateless"),
    steps=[
        Step("ingest", "Download the four lists", ingest, [SOURCE], list(RAW.values())),
        Step("refine", "Put them together by origin and country of asylum", refine, list(RAW.values()), [PAIRS]),
        Step("build_gold", "Add up by country and year", build_gold, [PAIRS], list(GOLD)),
    ],
)
