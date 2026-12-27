"""Regulations pipeline: the rules that agencies of the US government make and plan, and what presidents sign
→ Bronze → Silver → Gold (ADR-0193).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_regulations.documents_raw``, ``agencies_raw``, ``counts_raw``   as delivered
* ``slv_regulations.documents``, ``agencies``, ``counts``   with types
* ``gld_regulations.dim_agency``, ``dim_kind``, ``dim_president``
* ``gld_regulations.fct_document``   every rule, proposed rule and presidential document, with its summary
* ``gld_regulations.fct_document_agency``   the agencies of each document
* ``gld_regulations.fct_agency_year``, ``fct_usa_month``, ``fct_president_year``   how many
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
from pyiceberg.expressions import In
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import (
    BooleanType,
    DateType,
    IntegerType,
    ListType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

RAW_DOCUMENT, RAW_AGENCY = "brz_regulations.documents_raw", "brz_regulations.agencies_raw"
RAW_COUNT = "brz_regulations.counts_raw"
DOCUMENTS, AGENCIES, COUNTS = "slv_regulations.documents", "slv_regulations.agencies", "slv_regulations.counts"
AGENCY, KIND, PRESIDENT = (f"gld_regulations.dim_{n}" for n in ("agency", "kind", "president"))
DOCUMENT, DOCUMENT_AGENCY = "gld_regulations.fct_document", "gld_regulations.fct_document_agency"
AGENCY_YEAR, MONTH = "gld_regulations.fct_agency_year", "gld_regulations.fct_usa_month"
PRESIDENT_YEAR = "gld_regulations.fct_president_year"
SOURCE = "https://www.federalregister.gov"
CREDIT = "Source: Federal Register, Office of the Federal Register and US Government Publishing Office"
RULES_SINCE = 2015
COUNTED_SINCE = "1995-01-01"  # Of 1994, the source has only what presidents signed.
OPEN_DAYS = 100  # The source still completes documents of this age, for example with a longer time for comments.

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _BOOL, _DATE = StringType(), IntegerType(), LongType(), BooleanType(), DateType()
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


RAW_SCHEMAS = {
    RAW_DOCUMENT: _schema(
        [
            ("part", _TEXT, "Documents that were asked for together: rules of a month or what presidents signed"),
            ("year", _INT, "Year of the part"),
            ("document", _TEXT, "The document as JSON, as delivered"),
            *_META,
        ]
    ),
    RAW_AGENCY: _schema([("agency", _TEXT, "The agency as JSON, as delivered"), *_META]),
    RAW_COUNT: _schema(
        [("month", _TEXT, "First day of the month"), ("type", _TEXT, "Type"), ("documents", _LONG, "Number"), *_META]
    ),
}
BY_YEAR = PartitionSpec(PartitionField(2, 1000, IdentityTransform(), "year"))

_ID: Column = ("document_id", _TEXT, "Number of the document in the Federal Register")
_KIND: Column = ("kind", _TEXT, f"One of {', '.join(sql.KINDS)}. Joins to dim_kind")
_TITLE: Column = ("title", _TEXT, "Title")
_ABSTRACT: Column = ("abstract", _TEXT, "Summary of the agency in plain words. Presidential documents have none")
_ACTION: Column = ("action", _TEXT, "What it does, such as Final rule or Proposed rule; extension of comment period")
_PUBLISHED: Column = ("published_on", _DATE, "Day on which it was published")
_DATES: list[Column] = [
    ("effective_on", _DATE, "Day from which a rule applies"),
    ("comments_close_on", _DATE, "Last day on which people can say what they think of it"),
    ("signed_on", _DATE, "Day on which the president signed it"),
]
_SIGNIFICANT: Column = (
    "is_significant",
    _BOOL,
    "The White House looked at it before, because it costs much or is new policy. Empty: not told",
)
_CORRECTION: Column = ("is_correction", _BOOL, "Corrects or repeats another document. Leave it out when you count")
_PRESIDENT: Column = ("president", _TEXT, "President at that time. Joins to dim_president")
_ORDER: Column = ("executive_order", _INT, "Number of the executive order")
_REST: list[Column] = [
    ("pages", _INT, "Pages in the Federal Register"),
    ("topics", _TEXT, "Subjects, with ; between them"),
    ("citation", _TEXT, "Where it is printed, such as 91 FR 68887"),
    ("url", _TEXT, "Page with the whole text"),
]
_AGENCY_ID: Column = ("agency_id", _TEXT, "Number of the agency. Joins to dim_agency")
_AGENCY_NAME: Column = ("agency", _TEXT, "Name of the agency")
_YEAR: Column = ("year", _INT, "Year of publication")
_COMPLETE: Column = ("is_complete", _BOOL, "False: the period is not over yet. Do not compare it with whole ones")

SILVER: dict[str, tuple[Schema, str]] = {
    DOCUMENTS: (
        _schema(
            [
                _ID,
                _KIND,
                _TITLE,
                _ABSTRACT,
                _ACTION,
                _PUBLISHED,
                *_DATES,
                _SIGNIFICANT,
                _CORRECTION,
                _PRESIDENT,
                _ORDER,
                *_REST,
                (
                    "agencies",
                    ListType(100, _LONG, element_required=False),
                    "Numbers of its agencies",
                ),
                *_META,
            ],
            key=1,
        ),
        "Rules, proposed rules and presidential documents",
    ),
    AGENCIES: (
        _schema(
            [
                _AGENCY_ID,
                _AGENCY_NAME,
                ("short_name", _TEXT, "Letters such as EPA"),
                ("parent_id", _TEXT, "Agency that it is a part of"),
                ("description", _TEXT, "What it does"),
                ("url", _TEXT, "Its page in the Federal Register"),
                *_META,
            ],
            key=1,
        ),
        "Agencies of the US government, also those that no longer exist",
    ),
    COUNTS: (
        _schema(
            [
                ("month", _DATE, "First day of the month"),
                ("kind", _TEXT, "rule, proposed_rule, notice or presidential"),
                ("documents", _LONG, "Documents that were published"),
                *_META,
            ],
            key=2,
        ),
        "How many documents were published in each month since 1995",
    ),
}

GOLD: dict[str, tuple[Schema, str, Any, str]] = {
    ident: (_schema(columns, key=key), f"{comment}. {CREDIT}", rule, query)
    for ident, columns, key, comment, rule, query in (
        (
            AGENCY,
            [
                _AGENCY_ID,
                _AGENCY_NAME,
                ("short_name", _TEXT, "Letters such as EPA"),
                ("department_id", _TEXT, "The department that it belongs to, or its own number"),
                ("department", _TEXT, "Name of the department, or its own name"),
                ("description", _TEXT, "What it does"),
                ("url", _TEXT, "Its page in the Federal Register"),
            ],
            1,
            "Agencies of the US government and the department that each belongs to",
            rules.AGENCY,
            sql.AGENCY_SQL,
        ),
        (
            KIND,
            [_KIND, _TITLE, ("description", _TEXT, "What it is")],
            1,
            "Kinds of documents",
            rules.KIND,
            "",
        ),
        (
            PRESIDENT,
            [
                ("president", _TEXT, "Name"),
                ("first_document_on", _DATE, "First document in this data, which begins in 1994"),
                ("last_document_on", _DATE, "Newest document"),
                ("executive_orders", _LONG, "Executive orders since 1994, in all terms"),
                ("first_order", _INT, "Number of the first one"),
                ("last_order", _INT, "Number of the newest one"),
            ],
            1,
            "Presidents of the USA since 1994 and how many executive orders each signed",
            rules.PRESIDENT,
            sql.PRESIDENT_SQL,
        ),
        (
            DOCUMENT,
            [
                _ID,
                _KIND,
                _TITLE,
                _ABSTRACT,
                _ACTION,
                ("agency", _TEXT, "Its agencies, the department first"),
                ("department_id", _TEXT, "Department, or agency without one. Joins to dim_agency"),
                ("department", _TEXT, "Name of the department"),
                _PUBLISHED,
                *_DATES,
                _SIGNIFICANT,
                _CORRECTION,
                _PRESIDENT,
                _ORDER,
                *_REST,
            ],
            1,
            f"Every rule and proposed rule of the US government since {RULES_SINCE} and every executive order, "
            "proclamation and other document of a president since 1994, one row each, with title, summary and dates",
            rules.DOCUMENT,
            sql.DOCUMENT_SQL,
        ),
        (
            DOCUMENT_AGENCY,
            [_ID, _AGENCY_ID, _AGENCY_NAME, _KIND, _PUBLISHED],
            2,
            "The agencies of each document, with the departments that they belong to",
            rules.DOCUMENT_AGENCY,
            sql.DOCUMENT_AGENCY_SQL,
        ),
        (
            AGENCY_YEAR,
            [
                _AGENCY_ID,
                _YEAR,
                _AGENCY_NAME,
                ("rules", _LONG, "Rules, without corrections"),
                ("proposed_rules", _LONG, "Proposed rules, without corrections"),
                ("significant_rules", _LONG, "Rules that the White House looked at before"),
                ("rule_pages", _LONG, "Pages of its rules"),
                _COMPLETE,
            ],
            2,
            f"Rules and proposed rules of each agency by year since {RULES_SINCE}. A department has those of all its "
            "agencies, and a rule can have several: never add agencies up",
            rules.AGENCY_YEAR,
            sql.AGENCY_YEAR_SQL,
        ),
        (
            MONTH,
            [
                ("month", _DATE, "First day of the month"),
                ("kind", _TEXT, "rule, proposed_rule, notice or presidential. Joins to dim_kind"),
                ("documents", _LONG, "Documents that were published, corrections included"),
                ("documents_12_months", _LONG, "Documents in the 12 months that end with this one"),
                _COMPLETE,
            ],
            2,
            "How many rules, proposed rules, notices and presidential documents the US government published in each "
            "month since 1995",
            rules.MONTH,
            sql.MONTH_SQL,
        ),
        (
            PRESIDENT_YEAR,
            [
                ("president", _TEXT, "Name. Joins to dim_president"),
                _YEAR,
                ("executive_orders", _LONG, "Executive orders"),
                ("proclamations", _LONG, "Proclamations"),
                ("memoranda", _LONG, "Memoranda"),
                ("determinations", _LONG, "Determinations"),
                ("other_documents", _LONG, "Notices and others"),
                _COMPLETE,
            ],
            2,
            "What each president of the USA signed by year since 1994. A year in which the president changed has a row "
            "for both",
            rules.PRESIDENT_YEAR,
            sql.PRESIDENT_YEAR_SQL,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    today = today or dt.datetime.now(dt.UTC).date()
    year = int(params.get("first_year") or RULES_SINCE)
    if not 1995 <= year <= today.year:
        raise ValueError(f"first_year must be between 1995 and {today.year}")
    return year


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0, today: dt.date | None = None) -> StepOutcome:
    today = today or dt.datetime.now(dt.UTC).date()
    ensure_namespace(ctx.catalog, "brz_regulations", {"comment": f"Bronze: the Federal Register. {CREDIT}"})
    comment = {"comment": f"As delivered. {CREDIT}"}
    tables = {
        i: ensure_table(ctx.catalog, i, s, *([BY_YEAR] if i == RAW_DOCUMENT else []), properties=comment)
        for i, s in RAW_SCHEMAS.items()
    }
    have = set(ctx.sql(f"SELECT DISTINCT part FROM {_t(RAW_DOCUMENT)}")["part"].to_pylist())  # noqa: S608
    wanted = source.parts(first_year(ctx.params, today), today)
    old = today - dt.timedelta(days=OPEN_DAYS)
    todo = [p for p in wanted if p.name not in have or p.last >= old or ctx.params.get("reload")]
    now = dt.datetime.now(dt.UTC)
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": now}
    done = {"olh.run_id": ctx.run_id}
    url, loaded = get_settings().federal_register_url.rstrip("/"), 0
    with source.client(transport) as http:
        # A year at a time: what is there stays when the source stops to answer.
        for year in sorted({p.first.year for p in todo}):
            these = [p for p in todo if p.first.year == year]
            rows = [
                {"part": p.name, "year": year, "document": json.dumps(d, ensure_ascii=False), **stamps}
                for p in these
                for d in source.documents(http, url, p, wait_s)
            ]
            tbl = tables[RAW_DOCUMENT]
            if not rows:
                continue
            tbl.overwrite(
                conform(pa.Table.from_pylist(rows), tbl),
                overwrite_filter=In("part", [p.name for p in these]),
                snapshot_properties=done,
            )
            loaded += len(rows)
            ctx.log(f"{year}: {len(rows)} documents")
        agencies = [{"agency": json.dumps(a, ensure_ascii=False), **stamps} for a in source.agencies(http, url, wait_s)]
        counts = [
            {"month": month, "type": kind, "documents": n, **stamps}
            for kind in source.COUNTED
            for month, n in source.counts(http, url, kind, wait_s).items()
        ]
    for ident, found in ((RAW_AGENCY, agencies), (RAW_COUNT, counts)):
        tbl = tables[ident]
        tbl.overwrite(conform(pa.Table.from_pylist(found), tbl), snapshot_properties=done)
    ctx.lineage([SOURCE], list(RAW_SCHEMAS))
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=f"{loaded} documents of {len(todo)} periods")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_regulations", {"comment": f"Silver: the Federal Register with types. {CREDIT}"})
    con = duckdb.connect()
    con.register("raw_documents", ctx.sql(f"SELECT part, document::JSON AS document FROM {_t(RAW_DOCUMENT)}"))  # noqa: S608
    con.register("raw_agencies", ctx.sql(f"SELECT agency::JSON AS agency FROM {_t(RAW_AGENCY)}"))  # noqa: S608
    con.register("raw_counts", ctx.sql(f"SELECT month, type, documents FROM {_t(RAW_COUNT)}"))  # noqa: S608
    names = " ".join(f"WHEN '{theirs}' THEN '{ours}'" for theirs, ours in source.COUNTED.items())
    counts = (
        f"SELECT month::DATE AS month, CASE type {names} END AS kind, documents FROM raw_counts "  # noqa: S608
        f"WHERE month >= '{COUNTED_SINCE}'"
    )
    ready = {}
    for ident, query in ((DOCUMENTS, sql.DOCUMENTS_SQL), (AGENCIES, sql.AGENCIES_SQL), (COUNTS, counts)):
        ready[ident] = con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params={"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)},
        ).to_arrow_table()
    kinds = set(ready[DOCUMENTS]["kind"].to_pylist()) - set(sql.KINDS)
    if not ctx.quality(DOCUMENTS, "every type is known", not kinds, sorted(kinds), "none"):
        raise DataQualityError(f"The Federal Register has types of documents that are not known: {sorted(kinds)}")
    for ident, data in ready.items():
        schema, comment = SILVER[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(RAW_SCHEMAS), list(SILVER))
    n = ready[DOCUMENTS].num_rows
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} documents, {ready[AGENCIES].num_rows} agencies")


def build_gold(ctx: StepContext, today: dt.date | None = None) -> StepOutcome:
    today = today or dt.datetime.now(dt.UTC).date()
    ensure_namespace(ctx.catalog, "gld_regulations", {"comment": f"Gold: rules of the US government. {CREDIT}"})
    con = duckdb.connect()
    names = {"documents": DOCUMENTS, "agencies": AGENCIES, "counts": COUNTS}
    for name, ident in names.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    # Executive orders have numbers without a gap, so a missing one shows that something was not loaded.
    ((orders, span),) = con.sql(
        "SELECT count(DISTINCT executive_order), max(executive_order) - min(executive_order) + 1 FROM documents"
    ).fetchall()
    fits = orders == (span or 0)
    if not ctx.quality(DOCUMENT, "no executive order is missing", fits, orders, str(span)):
        raise DataQualityError(f"{orders} executive orders are there, and their numbers say that there are {span}")
    kinds = [{"kind": k, "title": t, "description": d} for k, (t, d) in sql.KINDS.items()]
    ready = {}
    for ident, (_, _, rule, query) in GOLD.items():
        if ident == KIND:
            data = pa.Table.from_pylist(kinds)
        else:
            query = query.format_map({n: n for n in names})
            data = con.sql(query, params={"today": today} if "$today" in query else None).to_arrow_table()
        validate(ctx, ident, rule, data)
        ready[ident] = data
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER), list(GOLD))
    ((rules_, plans),) = con.sql(
        "SELECT count(*) FILTER (kind = 'rule'), count(*) FILTER (kind = 'proposed_rule') FROM documents"
    ).fetchall()
    return StepOutcome(
        rows_in=ready[DOCUMENT].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(DOCUMENT).current_snapshot().snapshot_id,
        message=f"{rules_} rules, {plans} proposed rules and {orders} executive orders",
    )


pipeline = Pipeline(
    name="regulations_medallion",
    title="US rules, proposed rules and executive orders: Bronze → Silver → Gold",
    description="Loads what the US government publishes in its daily journal, the Federal Register: every rule and "
    "proposed rule since 2015 with its agency, summary and dates, and every executive order, proclamation and other "
    "document of a president since 1994. Counts them by agency, month and president in Gold.",
    domain="regulations",
    example="Which proposed rules can people still comment on?",
    params=[
        Param("first_year", "integer", RULES_SINCE, "Rules since this year, 1995 at the earliest"),
        Param("reload", "boolean", False, "Load everything again, also periods that are there"),
    ],
    validate=lambda p: (first_year(p), None)[1],
    refresh=Refresh("30 11 * * 1-5"),
    headlines=(
        Headline(
            "Rules of the US government in 12 months",
            MONTH,
            "documents_12_months",
            "month",
            "rules",
            "kind = 'rule' AND is_complete",
        ),
    ),
    joins=(
        Join(DOCUMENT, KIND, "kind"),
        Join(DOCUMENT, PRESIDENT, "president"),
        Join(DOCUMENT, AGENCY, "department_id", "agency_id"),
        Join(DOCUMENT_AGENCY, AGENCY, "agency_id"),
        Join(DOCUMENT_AGENCY, DOCUMENT, "document_id"),
        Join(DOCUMENT_AGENCY, KIND, "kind"),
        Join(AGENCY_YEAR, AGENCY, "agency_id"),
        Join(MONTH, KIND, "kind"),
        Join(PRESIDENT_YEAR, PRESIDENT, "president"),
    ),
    topics=(
        "regulation",
        "regulations",
        "federal rules",
        "proposed rule",
        "proposed rules",
        "new rules",
        "rulemaking",
        "executive order",
        "executive orders",
        "proclamation",
        "proclamations",
        "federal register",
        "public comment",
        "public comments",
        "deregulation",
        "red tape",
    ),
    steps=[
        Step("ingest", "Ask for the periods that are new or not final", ingest, [SOURCE], list(RAW_SCHEMAS)),
        Step("refine", "Give every document its kind, dates and agencies", refine, list(RAW_SCHEMAS), list(SILVER)),
        Step("build_gold", "Name agencies, count by month and president", build_gold, list(SILVER), list(GOLD)),
    ],
)
