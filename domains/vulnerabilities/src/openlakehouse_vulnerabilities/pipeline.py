"""Security flaws pipeline: every publicly known flaw of software and devices, how bad it is, who made the product, and
if it is used in attacks → Bronze → Silver → Gold (ADR-0204).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_vulnerabilities.flaws_raw``   what the NVD says about each CVE number, by file
* ``brz_vulnerabilities.exploited_raw``, ``likely_raw``, ``weaknesses_raw``   KEV of CISA, EPSS and CWE
* ``slv_vulnerabilities.flaws``, ``makers``, ``products``, ``weaknesses``
* ``gld_vulnerabilities.dim_flaw``, ``dim_maker``, ``dim_weakness``
* ``gld_vulnerabilities.fct_flaw_product``, ``fct_flaw_weakness``, ``fct_exploited``
* ``gld_vulnerabilities.fct_month``, ``fct_maker_year``, ``fct_weakness_year``
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter, defaultdict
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

from . import makers, rules, source
from . import transforms as sql

RAW, RAW_EXPLOITED, RAW_LIKELY, RAW_WEAKNESS = (
    f"brz_vulnerabilities.{n}_raw" for n in ("flaws", "exploited", "likely", "weaknesses")
)
FLAWS, MAKERS, PRODUCTS, WEAKNESSES = (
    f"slv_vulnerabilities.{n}" for n in ("flaws", "makers", "products", "weaknesses")
)
GOLD = {name: f"gld_vulnerabilities.{name}" for name in sql.GOLD}
MAKER, WEAKNESS, FLAW = (GOLD[n] for n in ("dim_maker", "dim_weakness", "dim_flaw"))
FLAW_PRODUCT, FLAW_WEAKNESS, EXPLOITED = (GOLD[n] for n in ("fct_flaw_product", "fct_flaw_weakness", "fct_exploited"))
MONTH, MAKER_YEAR, WEAKNESS_YEAR = (GOLD[n] for n in ("fct_month", "fct_maker_year", "fct_weakness_year"))
SOURCES = [
    "https://nvd.nist.gov/vuln/data-feeds",
    "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
    "https://www.first.org/epss",
    "https://cwe.mitre.org",
]
CREDIT = (
    "Sources: National Vulnerability Database (NIST), Known Exploited Vulnerabilities (CISA), EPSS (FIRST and "
    "Empirical Security), CVE and CWE, copyright The MITRE Corporation. Changed: joined, renamed and counted. Not "
    "endorsed by any of them"
)
AT_LEAST = 0.99  # So many of the flaws in attacks and with a probability must be in the list of all flaws.

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _BOOL, _DATE, _NUM = (
    StringType(),
    IntegerType(),
    LongType(),
    BooleanType(),
    DateType(),
    DoubleType(),
)
_CVE: Column = ("cve_id", _TEXT, "CVE number of the flaw")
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
        ("file", _INT, "Year of the CVE numbers in the file. 2002 has the ones before, too"),
        _CVE,
        ("record", _TEXT, "The record as JSON, without translations, links and version numbers"),
        ("checksum", _TEXT, "Checksum of the file, which says if it changed"),
        *_META,
    ]
)
BY_FILE = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="file"))
RAW_OTHERS = {
    RAW_EXPLOITED: _schema(
        [
            _CVE,
            ("maker", _TEXT, "Maker, as CISA writes it"),
            ("product", _TEXT, "Product, as CISA writes it"),
            ("name", _TEXT, "Name of the flaw"),
            ("added_on", _DATE, "Day on which CISA added it"),
            ("due_on", _DATE, "Until when US authorities must repair it"),
            ("required_action", _TEXT, "What to do"),
            ("is_ransomware", _BOOL, "It is known to be used by ransomware"),
            *_META,
        ]
    ),
    RAW_LIKELY: _schema(
        [
            _CVE,
            ("epss", _NUM, "Probability of an attack within 30 days, 0 to 1"),
            ("percentile", _NUM, "Share of all flaws with a lower or the same probability, 0 to 1"),
            ("scored_on", _DATE, "Day of the probability"),
            *_META,
        ]
    ),
    RAW_WEAKNESS: _schema(
        [
            ("cwe_id", _TEXT, "Number of the kind of mistake"),
            ("name", _TEXT, "Name"),
            ("description", _TEXT, "What it is"),
            ("part_of", _TEXT, "The wider kind that it belongs to"),
            *_META,
        ]
    ),
}

# What each column of Gold says. A column without a line here stops the tests.
DOCS = {
    "cve_id": "CVE number of the flaw. Joins to dim_flaw",
    "published_on": "Day on which it was published at the NVD",
    "attack_name": "Name of the flaw, only for those that are used in attacks",
    "description": "What it is",
    "maker": "Key of the company or project that made the product. Joins to dim_maker. Empty where nobody is named",
    "maker_name": "Name of the company or project that made the product",
    "product": "Product with the flaw. dim_flaw has the first one, fct_flaw_product has all",
    "products": "Number of products, with systems that only ship them",
    "weakness": "Kind of mistake (CWE number). Joins to dim_weakness",
    "weakness_name": "Kind of mistake",
    "severity": "CRITICAL, HIGH, MEDIUM or LOW. Until about 2015 there was no CRITICAL. Empty where nobody rated it",
    "score": "How bad it is, 0 to 10 (CVSS). The newest version of the score that the flaw has",
    "score_version": "Version of CVSS. Version 2.0 is older and has no CRITICAL",
    "attack_vector": "network: from anywhere. adjacent_network: from the same network. local. physical",
    "login_needed": "Rights that an attacker needs first: none, low or high",
    "user_action": "none: the attack works without a person who clicks. Otherwise one is needed",
    "is_automatable": "The attack can run by itself on many computers, says CISA. Empty where it did not look",
    "is_exploited": "It is used in attacks, says CISA (Known Exploited Vulnerabilities, since November 2021)",
    "exploited_known_on": "Day on which CISA added it to its list",
    "is_ransomware": "It is known to be used by ransomware",
    "has_exploit": "A way to use it is public, or it is used in attacks",
    "has_patch": "The NVD has a link to a repair. False does not say that there is none",
    "attack_probability": "Probability of an attack within the next 30 days, 0 to 1 (EPSS), as of the last load",
    "attack_percentile": "Share of all flaws that are less or equally likely to be attacked, 0 to 1",
    "changed_on": "Day of the last change at the NVD",
    "analysis": "done: the NVD analyzed it. waiting: not yet. not planned: the NVD will not",
    "link": "Page at the NVD",
    "name": "Name",
    "part_of": "The wider kind of mistake. Joins to dim_weakness",
    "part_of_name": "Name of the wider kind of mistake",
    "flaws": "Number of flaws",
    "critical": "Of these, the critical ones. 0 before about 2015, when there was no such rating",
    "high": "Of these, the ones rated high",
    "medium": "Of these, the ones rated medium",
    "low": "Of these, the ones rated low",
    "not_scored": "Of these, the ones that nobody rated",
    "exploited": "Of these, the ones that are used in attacks",
    "ransomware": "Of these, the ones that are used by ransomware",
    "waiting": "Of these, the ones that wait for the analysis of the NVD",
    "not_planned": "Of these, the ones that the NVD will not analyze",
    "makers": "Number of makers",
    "first_on": "Day of the first flaw",
    "last_on": "Day of the last flaw",
    "is_first": "The product that dim_flaw names",
    "is_main": "False: a system that only ships the product with the flaw, such as a Linux distribution",
    "added_on": "Day on which CISA added it to its list",
    "days_until_known": "Days from the publication until CISA knew of attacks. Below 0: the attacks came first",
    "due_on": "Until when US authorities must repair it",
    "days_to_repair": "Days that they have",
    "required_action": "What to do",
    "month": "First day of the month",
    "year": "Year of the publication",
    "mean_score": "Mean score of those with a score of version 3",
    "is_complete": "False: the period is not over yet. Do not compare it with whole ones",
}
COMMENTS = {
    "dim_flaw": "One row for each publicly known security flaw (CVE) of software and devices",
    "dim_maker": "Companies and projects whose products had security flaws. Many flaws also mean that a maker "
    "looks for them and tells. Systems that only ship a product with a flaw do not count",
    "dim_weakness": "Kinds of mistakes behind security flaws (CWE)",
    "fct_flaw_product": "Each product that has a security flaw",
    "fct_flaw_weakness": "Each kind of mistake behind a security flaw",
    "fct_exploited": "Security flaws that are used in attacks, with the day on which that was known",
    "fct_month": "Security flaws by the month of their publication",
    "fct_maker_year": "Security flaws by maker and year. A flaw in products of two makers counts "
    "for both, one in a system that only ships the product does not",
    "fct_weakness_year": "Security flaws by kind of mistake and year. A flaw with two kinds counts for both",
}


def first_file(params: dict[str, Any], today: dt.date) -> int:
    year = int(params.get("first_file") or source.FIRST_YEAR)
    if not source.FIRST_YEAR <= year <= today.year:
        raise ValueError(f"first_file must be from {source.FIRST_YEAR} to {today.year}")
    return year


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0, today: dt.date | None = None) -> StepOutcome:
    today = today or dt.datetime.now(dt.UTC).date()
    ensure_namespace(ctx.catalog, "brz_vulnerabilities", {"comment": f"Bronze: security flaws. {CREDIT}"})
    comment = {"comment": f"As delivered. {CREDIT}"}
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, BY_FILE, properties=comment)
    have = ctx.sql(f"SELECT DISTINCT file, checksum FROM {_t(RAW)}")  # noqa: S608
    known = dict(zip(have["file"].to_pylist(), have["checksum"].to_pylist(), strict=True))
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}
    done, cfg, loaded, changed = {"olh.run_id": ctx.run_id}, get_settings(), 0, 0
    url = cfg.nvd_url.rstrip("/")
    with source.client(transport) as http:
        lacking: list[str] = []
        newest = None
        for year in range(first_file(ctx.params, today), today.year + 1):
            try:
                checksum = source.version(http, url, year, wait_s)
            except source.Missing as e:
                ctx.log(str(e))
                lacking.append(str(e))
                continue
            if lacking:  # a hole: the source has a later year and not this one
                raise source.Missing(f"{lacking[0]}, but the one for {year} is there")
            newest = year
            if known.get(year) == checksum:
                continue
            # A year at a time: what is there stays when the source stops to answer.
            with source.download(http, url, year, checksum, wait_s) as packed:
                rows = [
                    {
                        "file": year,
                        "cve_id": r["id"],
                        "record": json.dumps(source.brief(r), ensure_ascii=False),
                        "checksum": checksum,
                        **stamps,
                    }
                    for r in source.records(packed, year)
                ]
            if not rows:
                raise source.SourceError(f"The file {year} of {source.NVD} has no records")
            data = conform(pa.Table.from_pylist(rows), tbl)
            tbl.overwrite(data, overwrite_filter=EqualTo("file", year), snapshot_properties=done)
            loaded, changed = loaded + len(rows), changed + 1
            ctx.log(f"{year}: {len(rows)} flaws")
        if newest is None:
            raise source.Missing(lacking[0])
        # The file of a new year can come some days late, and a recording of the source, as in the tests of a release,
        # does not grow with the calendar: the older years are still right, so this warns (ADR-0260).
        ctx.quality(RAW, f"the file of {today.year} is there", newest == today.year, newest, today.year, warn_only=True)
        exploited = source.exploited(http, cfg.kev_url, wait_s)
        day, likely = source.likely(http, cfg.epss_url, wait_s)
        weaknesses = source.weaknesses(http, cfg.cwe_url, wait_s)
    others = {
        RAW_EXPLOITED: exploited,
        RAW_LIKELY: [{**r, "scored_on": day} for r in likely],
        RAW_WEAKNESS: weaknesses,
    }
    for ident, rows in others.items():
        other = ensure_table(ctx.catalog, ident, RAW_OTHERS[ident], properties=comment)
        found = pa.Table.from_pylist([{**r, **stamps} for r in rows])
        other.overwrite(conform(found, other), snapshot_properties=done)
    ctx.lineage(SOURCES, [RAW, *others])
    return StepOutcome(
        rows_in=loaded,
        rows_out=loaded,
        message=f"{loaded} flaws from {changed} files that are new or changed, {len(exploited)} used in attacks",
    )


def _iceberg(kind: pa.DataType) -> Any:
    known = {pa.date32(): _DATE, pa.bool_(): _BOOL, pa.float64(): _NUM, pa.int64(): _LONG, pa.int32(): _INT}
    return known.get(kind, _TEXT)


def _write(ctx: StepContext, ident: str, data: pa.Table, comment: str, docs: dict[str, str]) -> int:
    columns: list[Column] = [
        (f.name, _iceberg(f.type), docs.get(f.name, f.name.replace("_", " "))) for f in data.schema
    ]
    tbl = ensure_table(ctx.catalog, ident, _schema(columns), properties={"comment": f"{comment}. {CREDIT}"})
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    return int(tbl.current_snapshot().snapshot_id)


def _makers(con: duckdb.DuckDBPyConnection) -> None:
    """Tables ``maker_keys`` (each name that is written, with its maker) and ``makers``."""
    own = con.sql(
        "SELECT p[1], count(*) FROM (SELECT cve_id, unnest(list_distinct(list_transform(affected, lambda x: [x[1]]))) "
        "AS p FROM flaws_raw) WHERE p[1] IS NOT NULL GROUP BY 1"
    ).fetchall()
    theirs = [
        n
        for (n,) in con.sql(
            "SELECT DISTINCT p[1] FROM (SELECT unnest(named) AS p FROM flaws_raw) WHERE p[1] IS NOT NULL"
        ).fetchall()
    ]
    pairs = con.sql(
        "SELECT affected[1][1], named_first[1][1] FROM flaws_raw "
        "WHERE len(list_distinct(list_transform(affected, lambda x: x[1]))) = 1 "
        "AND len(list_distinct(list_transform(named_first, lambda x: x[1]))) = 1"
    ).fetchall()
    keys = {n: makers.key(n) for n in {*(n for n, _ in own), *theirs}}
    learned = makers.same((keys[a], keys[b]) for a, b in pairs if a and b and keys[a] and keys[b])  # type: ignore[misc]
    final = {n: learned.get(k, k) for n, k in keys.items() if k}
    names: dict[str, Counter[str]] = defaultdict(Counter)
    for name, n in own:
        if name in final:
            names[final[name]][name] += n
    written = {final[n]: n for n in theirs if n in final}
    every = sorted(set(final.values()))
    con.register("k", pa.table({"written": list(final), "maker": list(final.values())}))
    con.register("m", pa.table({"maker": every, "name": [makers.label(k, names[k], written.get(k, k)) for k in every]}))
    con.execute("CREATE TABLE maker_keys AS SELECT * FROM k; CREATE TABLE makers AS SELECT * FROM m")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_vulnerabilities", {"comment": f"Silver: security flaws. {CREDIT}"})
    con = duckdb.connect()
    # File by file, because the text of all records at once needs gigabytes.
    files = ctx.sql(f"SELECT DISTINCT file FROM {_t(RAW)} ORDER BY 1")["file"].to_pylist()  # noqa: S608
    for i, year in enumerate(files):
        con.register("raw", ctx.sql(f"SELECT cve_id, record FROM {_t(RAW)} WHERE file = {int(year)}"))  # noqa: S608
        query = f"WITH rows_raw AS (SELECT cve_id, record::JSON AS record FROM raw) {sql.FLAWS}"
        con.execute(f"INSERT INTO flaws_raw {query}" if i else f"CREATE TABLE flaws_raw AS {query}")
        con.unregister("raw")
    ((rows, single),) = con.sql("SELECT count(*), count(DISTINCT cve_id) FROM flaws_raw").fetchall()
    if not ctx.quality(FLAWS, "every flaw is there once", rows == single, single, rows):
        raise DataQualityError(f"{rows - single} CVE numbers are in two files")
    _makers(con)
    flaws = con.sql(
        "SELECT * EXCLUDE (affected, named_first, named, weaknesses), array_to_string(weaknesses, ',') AS weaknesses "
        "FROM flaws_raw"
    ).to_arrow_table()
    _write(ctx, FLAWS, flaws, "Security flaws, also those that were withdrawn (status Rejected)", {})
    _write(ctx, MAKERS, con.sql("SELECT * FROM makers ORDER BY 1").to_arrow_table(), "Makers of products", {})
    _write(ctx, PRODUCTS, con.sql(sql.PRODUCTS).to_arrow_table(), "Products with a flaw. place 1 is named first", {})
    # Some flaws have a kind that CWE withdrew since: it keeps its number as a name.
    con.register("cwe", ctx.sql(f"SELECT cwe_id, name, description, part_of FROM {_t(RAW_WEAKNESS)}"))  # noqa: S608
    kinds = con.sql(
        "SELECT * FROM cwe UNION ALL SELECT DISTINCT w, w || ' (withdrawn)', NULL, NULL FROM "
        "(SELECT unnest(weaknesses) AS w FROM flaws_raw) WHERE w NOT IN (SELECT cwe_id FROM cwe)"
    ).to_arrow_table()
    _write(ctx, WEAKNESSES, kinds, "Kinds of mistakes", {})
    ctx.lineage([RAW, RAW_WEAKNESS], [FLAWS, MAKERS, PRODUCTS, WEAKNESSES])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{rows} flaws")


def build_gold(ctx: StepContext, today: dt.date | None = None) -> StepOutcome:
    today = today or dt.datetime.now(dt.UTC).date()
    ensure_namespace(ctx.catalog, "gld_vulnerabilities", {"comment": f"Gold: security flaws. {CREDIT}"})
    con = duckdb.connect()
    for name, ident in {
        "flaws_silver": FLAWS,
        "makers": MAKERS,
        "products": PRODUCTS,
        "weaknesses": WEAKNESSES,
        "exploited": RAW_EXPLOITED,
        "likely": RAW_LIKELY,
    }.items():
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))  # noqa: S608
    con.execute(
        "CREATE TABLE flaws AS SELECT * REPLACE (string_split(nullif(weaknesses, ''), ',') AS weaknesses) "
        "FROM flaws_silver"
    )
    for name in ("exploited", "likely"):
        ((n, there),) = con.sql(
            f"SELECT count(*), count(f.cve_id) FROM {name} x LEFT JOIN flaws f USING (cve_id)"  # noqa: S608
        ).fetchall()
        whole = int(ctx.params.get("first_file") or 0) <= source.FIRST_YEAR
        if not ctx.quality(FLAW, f"nearly all of {name} are known flaws", there >= AT_LEAST * n or not whole, there, n):
            raise DataQualityError(f"{n - there} of {n} flaws in {name} are not in the list of all flaws")
    con.execute(f"CREATE TABLE flaw AS {sql.FLAW}")
    con.execute(
        "CREATE TABLE flaw_weakness AS SELECT DISTINCT cve_id, unnest(weaknesses) AS weakness FROM flaws "
        "WHERE status <> 'Rejected'"
    )
    ready = {}
    for name, query in sql.GOLD.items():
        ready[name] = con.sql(query, params={"today": today} if "$today" in query else None).to_arrow_table()
        validate(ctx, GOLD[name], rules.RULES[name], ready[name])
    snapshots = {name: _write(ctx, GOLD[name], data, COMMENTS[name], DOCS) for name, data in ready.items()}
    ctx.lineage([FLAWS, MAKERS, PRODUCTS, WEAKNESSES, RAW_EXPLOITED, RAW_LIKELY], list(GOLD.values()))
    return StepOutcome(
        rows_in=ready["dim_flaw"].num_rows,
        rows_out=sum(d.num_rows for d in ready.values()),
        snapshot_id=snapshots["dim_flaw"],
        message=f"{ready['dim_flaw'].num_rows} flaws of {ready['dim_maker'].num_rows} makers, "
        f"{ready['fct_exploited'].num_rows} used in attacks",
    )


pipeline = Pipeline(
    name="vulnerabilities_medallion",
    title="Security flaws and attacks: Bronze → Silver → Gold",
    description="Loads every publicly known security flaw of software and devices (CVE) from the US government: how "
    "bad it is, which maker and product, what mistake, if it is used in attacks and by ransomware, and how "
    "likely an attack is in the next 30 days. Free, without a key. The first run loads 250 MB, later ones less.",
    domain="vulnerabilities",
    example="Which makers had the most security flaws used in attacks this year?",
    params=[
        Param("first_file", "integer", source.FIRST_YEAR, "CVE numbers since this year. 2002 has the ones before, too")
    ],
    validate=lambda p: (first_file(p, dt.datetime.now(dt.UTC).date()), None)[1],
    refresh=Refresh("0 14 * * *"),
    headlines=(
        Headline("New security flaws in a month", MONTH, "flaws", "month", "flaws", "is_complete"),
        Headline(
            "New security flaws in a month that are used in attacks", MONTH, "exploited", "month", "", "is_complete"
        ),
    ),
    joins=(
        Join(FLAW, MAKER, "maker"),
        Join(FLAW, WEAKNESS, "weakness"),
        Join(FLAW_PRODUCT, FLAW, "cve_id"),
        Join(FLAW_PRODUCT, MAKER, "maker"),
        Join(FLAW_WEAKNESS, FLAW, "cve_id"),
        Join(FLAW_WEAKNESS, WEAKNESS, "weakness"),
        Join(EXPLOITED, FLAW, "cve_id"),
        Join(EXPLOITED, MAKER, "maker"),
        Join(MAKER_YEAR, MAKER, "maker"),
        Join(WEAKNESS_YEAR, WEAKNESS, "weakness"),
    ),
    topics=(
        "vulnerability",
        "vulnerabilities",
        "security flaw",
        "security flaws",
        "security hole",
        "security holes",
        "cve",
        "cves",
        "cvss",
        "cwe",
        "epss",
        "exploited",
        "exploit",
        "exploits",
        "ransomware",
        "zero-day",
        "cybersecurity",
        "patch",
        "patches",
    ),
    steps=[
        Step("ingest", "Load the files that are new or changed", ingest, SOURCES, [RAW, *RAW_OTHERS]),
        Step(
            "refine",
            "Give each flaw types and one name for each maker",
            refine,
            [RAW, RAW_WEAKNESS],
            [FLAWS, MAKERS, PRODUCTS, WEAKNESSES],
        ),
        Step(
            "build_gold",
            "Join, name and count",
            build_gold,
            [FLAWS, MAKERS, PRODUCTS, WEAKNESSES, RAW_EXPLOITED, RAW_LIKELY],
            list(GOLD.values()),
        ),
    ],
)
