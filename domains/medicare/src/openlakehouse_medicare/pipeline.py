"""Medicare medallion pipeline: what the health insurance of the US government spends on each drug, and on the care of
people in each state and county → Bronze → Silver → Gold (ADR-0175).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_medicare.drugs_raw``, ``regions_raw``       the figures as delivered, as text, one partition for each edition
* ``slv_medicare.drugs``, ``regions``, ``services`` checked figures, typed, from the newest edition of each year
* ``slv_medicare.rejects``                          rows that were set aside, with the reason
* ``gld_medicare.dim_drug``                         drugs with their generic name
* ``gld_medicare.fct_drug_year``, ``fct_drug_maker_year``   spending on each drug, and by its maker
* ``gld_medicare.fct_drug_recent``                  the same for the last quarters, Part D only
* ``gld_medicare.fct_program_year``                 each program as a whole
* ``gld_medicare.fct_year``, ``fct_state_year``, ``fct_county_year``   people, payments and hospital use by place
* ``gld_medicare.fct_service_year``, ``fct_state_service_year``        the payments by kind of care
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
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

DRUGS_RAW, REGIONS_RAW = "brz_medicare.drugs_raw", "brz_medicare.regions_raw"
DRUGS, REGIONS, SERVICES = "slv_medicare.drugs", "slv_medicare.regions", "slv_medicare.services"
REJECTS = "slv_medicare.rejects"
SOURCE = "https://data.cms.gov"
CREDIT = "Source: US Centers for Medicare & Medicaid Services"
KNOWN_REASONS = ("no single state", "county unknown")  # rows of the source that belong to no place: no mistake

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _BOOL = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType()
_META: list[Column] = [
    ("_batch_id", _TEXT, "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_PART: list[Column] = [
    ("part", _TEXT, "Dataset and edition"),
    ("dataset", _TEXT, "Dataset"),
    ("edition", _INT, "Newest year of the edition"),
    ("file", _TEXT, "Path of the file"),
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
DRUGS_RAW_SCHEMA = _schema([*_PART, *((c, _TEXT, "As delivered") for c in source.DRUG_COLUMNS), *_META])
REGIONS_RAW_SCHEMA = _schema([*_PART, *((c.lower(), _TEXT, "As delivered") for c in source.REGION_COLUMNS), *_META])

_PROGRAM: Column = (
    "program",
    _TEXT,
    "Medicare Part D: drugs from the pharmacy, for people over 65 or disabled. Medicare Part B: drugs that a doctor "
    "gives, such as infusions. Medicaid: people with little money",
)
_DRUG: Column = ("drug_id", _TEXT, "Drug and its generic name. Joins to dim_drug")
_MAKER: Column = ("maker", _TEXT, "Company on the label, shortened by the source")
_YEAR: Column = ("year", _INT, "Calendar year")
_SPENT: list[Column] = [
    ("spending_usd", _NUM, "What was paid, US dollars, by the program, the insurer and the patient together. Rebates "
     "of the makers are not taken off, and they are large for many brands"),
    ("units", _NUM, "Units that were given: tablets, millilitres, grams or others"),
    ("claims", _LONG, "Prescriptions that were filled, or for Part B treatments"),
    ("people", _LONG, "People who had it. Empty: fewer than 11, or Medicaid. Do not add it up over drugs: a person "
     "takes several"),
    ("per_claim_usd", _NUM, "spending_usd divided by claims"),
    ("per_person_usd", _NUM, "spending_usd divided by people"),
]  # fmt: skip
_PRICE: Column = ("unit_price_usd", _NUM, "Average paid for a unit, weighted by the source over strengths and forms")
_MIXED: Column = (
    "is_mixed",
    _BOOL,
    "Several products or forms in one row, such as tablets and drops: unit_price_usd is an average of unlike things",
)
_AGE: Column = ("age_group", _TEXT, "All, <65 (disabled people) or >=65. Take one of them, usually All")
_STATE: Column = ("state_code", _TEXT, "State where the people live, such as TX. Joins to dim_state")
_COUNTY: Column = (
    "county_code",
    _TEXT,
    "Number of the county (FIPS). Joins to gld_us_counties.dim_county",
)
_SERVICE: Column = ("service", _TEXT, "Kind of care: " + ", ".join(source.SERVICES))
_PLACE: list[Column] = [
    ("people", _LONG, "People with Medicare. Never add years"),
    ("people_original", _LONG, "Of them those that the government insures itself (Original Medicare, Parts A and B). "
     "All payments and hospital figures are about them"),
    ("people_private_plan", _LONG, "Of them those in a private plan (Medicare Advantage)"),
    ("private_plan_pct", _NUM, "people_private_plan as % of the people with both parts of Medicare, "
     "who are people_private_plan and people_original"),
    ("average_age", _NUM, "Average age, whole years"),
    ("women_pct", _NUM, "Women, %"),
    ("with_medicaid_pct", _NUM, "People who also have Medicaid, because they have little money, %"),
    ("payments_usd", _NUM, "What Original Medicare paid for care, US dollars. Without drugs from the pharmacy"),
    ("per_person_usd", _NUM, "payments_usd for each person with Original Medicare"),
    ("per_person_same_price_usd", _NUM, "The same as if care had the same price everywhere. Compare places with it"),
    ("hospital_stays_per_1000", _NUM, "Hospital stays for 1,000 people"),
    ("readmitted_pct", _NUM, "Hospital stays after which the person was back within 30 days, %"),
    ("emergency_visits_per_1000", _NUM, "Visits to an emergency room for 1,000 people"),
]  # fmt: skip
_CARE: list[Column] = [
    ("payments_usd", _NUM, "What Original Medicare paid for it, US dollars"),
    ("per_person_usd", _NUM, "payments_usd for each person with Original Medicare, also those who did not need it"),
    ("per_person_same_price_usd", _NUM, "The same as if care had the same price everywhere"),
    ("people_with_it", _LONG, "People who had this care in the year"),
    ("people_with_it_pct", _NUM, "The same as % of the people with Original Medicare"),
]

DRUGS_SCHEMA = _schema(
    [
        _PROGRAM,
        ("is_recent", _BOOL, "From the file of the last quarters"),
        _DRUG,
        ("drug", _TEXT, "Name"),
        ("generic_name", _TEXT, "Generic name"),
        _MIXED,
        ("is_total", _BOOL, "All makers together"),
        _MAKER,
        _YEAR,
        ("through_quarter", _INT, "Last quarter that is counted"),
        *_SPENT[:4],
        _PRICE,
        ("is_price_doubtful", _BOOL, "The source warns about the average price"),
        *_META,
    ]
)
REGIONS_SCHEMA = _schema(
    [
        ("level", _TEXT, "national, state or county"),
        _STATE,
        _COUNTY,
        ("county", _TEXT, "County"),
        _YEAR,
        _AGE,
        *(c for c in _PLACE if not c[0].startswith(("per_person", "private_plan"))),
        ("payments_same_price_usd", _NUM, "Payments as if care had the same price everywhere"),
        *_META,
    ]
)
SERVICES_SCHEMA = _schema(
    [
        ("level", _TEXT, "national, state or county"),
        _STATE,
        _COUNTY,
        _YEAR,
        _AGE,
        _SERVICE,
        ("payments_usd", _NUM, "Payments"),
        ("payments_same_price_usd", _NUM, "Payments as if care had the same price everywhere"),
        ("people_with_it", _LONG, "People who had it"),
        ("people_original", _LONG, "People with Original Medicare"),
        *_META,
    ]
)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", _TEXT, "Dataset"),
        ("name", _TEXT, "Drug or place as delivered"),
        ("period", _TEXT, "Period as delivered"),
        ("value", _TEXT, "Spending as delivered"),
        ("reason", _TEXT, "Why it was set aside"),
        *_META,
    ]
)
_REBATES = "Before rebates of the makers, which the source may not publish"
# Table: columns, how many of them are the key, comment, SQL, contract.
GOLD: dict[str, tuple[Schema, str, str, Any]] = {
    f"gld_medicare.{name}": (_schema(columns, key), f"{comment}. {CREDIT}", query, contract)
    for name, columns, key, comment, query, contract in (
        (
            "dim_drug",
            [
                ("drug_id", _TEXT, "Drug and its generic name, small letters"),
                ("drug", _TEXT, "Name, such as Eliquis. A drug without a brand has its generic name here"),
                ("generic_name", _TEXT, "Substance, such as Apixaban. Long names are shortened by the source"),
                ("is_brand", _BOOL, "Sold under a brand name. Empty: no medicine, "
                 "mostly skin substitutes from human or animal tissue"),
                ("programs", _TEXT, "Programs that paid for it"),
                ("first_year", _INT, "First year with spending in these files"),
                ("last_year", _INT, "Newest year with spending in these files"),
            ],
            1,
            "Drugs that Medicare or Medicaid paid for. Several drugs can have the same generic_name. Join on drug_id",
            sql.DIM_DRUG_SQL,
            rules.DRUG,
        ),
        (
            "fct_drug_year",
            [
                _PROGRAM,
                _DRUG,
                _YEAR,
                *_SPENT,
                _PRICE,
                _MIXED,
                ("is_price_doubtful", _BOOL, "The source warns that the average price is not reliable"),
                ("unit_price_change_pct", _NUM, "Change of unit_price_usd from the year before, %. A new package size "
                 "can cause it too"),
            ],
            3,
            f"Spending of Medicare and Medicaid on each drug and year, all makers together. {_REBATES}",
            sql.DRUG_YEAR_SQL,
            rules.DRUG_YEAR,
        ),
        (
            "fct_drug_maker_year",
            [_PROGRAM, _DRUG, _MAKER, _YEAR, *_SPENT, _PRICE],
            4,
            f"Spending on each drug, year and company that makes it. Part B does not name the maker. {_REBATES}",
            sql.MAKER_YEAR_SQL,
            rules.MAKER_YEAR,
        ),
        (
            "fct_drug_recent",
            [
                _DRUG,
                _YEAR,
                ("through_quarter", _INT, "Counted from January to the end of this quarter"),
                ("is_whole_year", _BOOL, "All four quarters. Do not compare a part of a year with a whole one"),
                *(c for c in _SPENT if c[0] != "units"),
            ],
            2,
            "Newest spending of Medicare Part D on each drug, preliminary: the last year and this year so far. The "
            f"earlier years are in fct_drug_year. {_REBATES}",
            sql.RECENT_SQL,
            rules.RECENT,
        ),
        (
            "fct_program_year",
            [
                _PROGRAM,
                _YEAR,
                ("drugs", _LONG, "Drugs that were paid for"),
                ("spending_usd", _NUM, "Spending on all drugs, US dollars"),
                ("claims", _LONG, "Prescriptions that were filled, or for Part B treatments"),
                ("per_claim_usd", _NUM, "spending_usd divided by claims"),
                ("generic_spending_pct", _NUM, "Part of the spending for drugs without a brand name, %"),
                ("generic_claims_pct", _NUM, "Part of the claims for drugs without a brand name, %"),
            ],
            2,
            f"Spending of each program on all drugs, by year. {_REBATES}",
            sql.PROGRAM_YEAR_SQL,
            rules.PROGRAM_YEAR,
        ),
        (
            "fct_year",
            [_YEAR, _AGE, *_PLACE],
            2,
            "Medicare in the whole country by year: people, payments for care, hospital use",
            sql.YEAR_SQL,
            rules.YEAR,
        ),
        (
            "fct_state_year",
            [_STATE, _YEAR, _AGE, *_PLACE],
            3,
            "Medicare in each state by year: people, payments for care, hospital use",
            sql.STATE_YEAR_SQL,
            rules.STATE_YEAR,
        ),
        (
            "fct_county_year",
            [_COUNTY, _YEAR, ("county", _TEXT, "County"), _STATE, *_PLACE],
            2,
            "Medicare in each county by year: people, payments for care, hospital use. Empty: too few people to say",
            sql.COUNTY_YEAR_SQL,
            rules.COUNTY_YEAR,
        ),
        (
            "fct_service_year",
            [_YEAR, _SERVICE, *_CARE],
            2,
            "Payments of Original Medicare in the whole country by year and kind of care",
            sql.SERVICE_YEAR_SQL,
            rules.SERVICE_YEAR,
        ),
        (
            "fct_state_service_year",
            [_STATE, _YEAR, _SERVICE, *_CARE],
            3,
            "Payments of Original Medicare by state, year and kind of care",
            sql.STATE_SERVICE_YEAR_SQL,
            rules.STATE_SERVICE_YEAR,
        ),
    )
}  # fmt: skip


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_medicare", {"comment": f"Bronze: Medicare figures as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered. {CREDIT}"}
    drugs = ensure_table(ctx.catalog, DRUGS_RAW, DRUGS_RAW_SCHEMA, BY_PART, properties=comment)
    regions = ensure_table(ctx.catalog, REGIONS_RAW, REGIONS_RAW_SCHEMA, BY_PART, properties=comment)
    known = {
        r["part"]: r["file"]
        for r in ctx.sql(
            f"SELECT DISTINCT part, file FROM {_t(DRUGS_RAW)} UNION SELECT DISTINCT part, file FROM {_t(REGIONS_RAW)}"  # noqa: S608
        ).to_pylist()
    }
    url, loaded = get_settings().medicare_url.rstrip("/"), 0
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    with source.client(transport) as http:
        for file in source.files(http, url, wait_s):
            if known.get(file.part) == file.path:
                continue
            rows = source.rows(http, url, file, wait_s)
            if not rows.num_rows:
                raise DataQualityError(f"{file.path} is empty")
            stamps = {**file._asdict(), "part": file.part, "_batch_id": ctx.run_id, "_ingested_at": now}
            stamps["file"] = stamps.pop("path")
            for name, value in stamps.items():
                rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
            tbl = regions if file.dataset == source.REGIONS else drugs
            # An edition is replaced as a whole. The older ones stay: a new one drops its oldest year.
            tbl.overwrite(
                conform(rows, tbl),
                overwrite_filter=EqualTo("part", file.part),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
            loaded += rows.num_rows
            ctx.log(f"{file.part}: {rows.num_rows} rows")
    ctx.lineage([SOURCE], [DRUGS_RAW, REGIONS_RAW])
    message = f"{loaded} rows" if loaded else "the newest editions are loaded already"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def _newest(ctx: StepContext, ident: str, period: str) -> pa.Table:
    """Each year from the newest edition that has it."""
    return ctx.sql(
        f"SELECT * FROM {_t(ident)} QUALIFY edition = max(edition) OVER (PARTITION BY dataset, left({period}, 4))"  # noqa: S608
    )


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_medicare", {"comment": f"Silver: checked Medicare figures. {CREDIT}"})
    con = duckdb.connect()
    con.register("batch", _newest(ctx, DRUGS_RAW, "period"))
    con.execute(f"CREATE TABLE drugs AS {sql.DRUG_SILVER_SQL}")
    con.unregister("batch")
    con.register("batch", _newest(ctx, REGIONS_RAW, "year"))
    con.execute(f"CREATE TABLE sorted AS {sql.REGION_SILVER_SQL}")
    con.execute(
        "CREATE TABLE rejects AS SELECT program AS dataset, raw_drug AS name, raw_period AS period, "
        "raw_spending AS value, reason, _batch_id, _ingested_at FROM drugs WHERE reason IS NOT NULL UNION ALL "
        f"SELECT '{source.REGIONS}', raw_place, raw_year, payments_usd::VARCHAR, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL"
    )
    con.execute(f"CREATE TABLE services AS {sql.SERVICE_SILVER_SQL}")
    ((total,),) = con.sql("SELECT (SELECT count(*) FROM drugs) + (SELECT count(*) FROM sorted)").fetchall()
    ((bad,),) = con.sql(f"SELECT count(*) FROM rejects WHERE reason NOT IN {KNOWN_REASONS}").fetchall()
    if not ctx.quality(DRUGS, "less than 1% set aside", bad < 0.01 * total, bad, f"of {total}"):
        raise DataQualityError(f"{bad} of {total} rows broke a rule")
    for query in (sql.DRUG_CHECK_SQL, sql.REGION_CHECK_SQL):
        places = {
            "drugs": "(SELECT * FROM drugs WHERE reason IS NULL)",
            "regions": "(SELECT * FROM sorted WHERE reason IS NULL)",
            "services": "services",
        }
        for name, ok, found, wanted in con.sql(query.format_map(places)).fetchall():
            if not ctx.quality(DRUGS if "makers" in name else REGIONS, name, bool(ok), found, wanted):
                raise DataQualityError(f"The figures of Medicare do not add up: {name} ({found}, {wanted})")
    good = 0
    for ident, schema, query in (
        (DRUGS, DRUGS_SCHEMA, "SELECT * FROM drugs WHERE reason IS NULL ORDER BY program, year, drug_id, maker"),
        (REGIONS, REGIONS_SCHEMA, "SELECT * FROM sorted WHERE reason IS NULL ORDER BY level, year, state_code"),
        (SERVICES, SERVICES_SCHEMA, "SELECT * FROM services ORDER BY level, year, state_code"),
        (REJECTS, REJECTS_SCHEMA, "SELECT * FROM rejects ORDER BY 1, 2, 3"),
    ):
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"Checked figures. {CREDIT}"})
        data = con.sql(query).to_arrow_table()
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        good += data.num_rows if ident in (DRUGS, REGIONS) else 0
    if bad:
        ctx.log(f"Set {bad} rows aside in {REJECTS}", "WARN")
    ctx.lineage([DRUGS_RAW, REGIONS_RAW], [DRUGS, REGIONS, SERVICES, REJECTS])
    return StepOutcome(rows_in=total, rows_out=good, message=f"{good} rows, {total - good} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_medicare", {"comment": f"Gold: what Medicare and Medicaid spend. {CREDIT}"})
    con = duckdb.connect()
    for name, ident in (("drugs", DRUGS), ("regions", REGIONS), ("services", SERVICES)):
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))  # noqa: S608
    places = {name: name for name in ("drugs", "regions", "services", "dim_drug")} | {"drug_year": "fct_drug_year"}
    ready = {}
    for ident, (_, _, query, contract) in GOLD.items():
        data = ready[ident] = con.sql(query.format_map(places)).to_arrow_table()
        validate(ctx, ident, contract, data)
        con.register(ident.split(".")[1], data)
    # Nothing is written before every table has passed. The drugs go first, so that no figure is without its drug.
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([DRUGS, REGIONS, SERVICES], list(GOLD))
    total = sum(data.num_rows for data in ready.values())
    drugs, counties = (ready[f"gld_medicare.{name}"].num_rows for name in ("dim_drug", "fct_county_year"))
    return StepOutcome(
        rows_in=total,
        rows_out=total,
        snapshot_id=ctx.catalog.load_table("gld_medicare.fct_drug_year").current_snapshot().snapshot_id,
        message=f"{drugs} drugs, {counties} rows for counties",
    )


def _joins() -> tuple[Join, ...]:
    drugs = ("fct_drug_year", "fct_drug_maker_year", "fct_drug_recent")
    states = ("fct_state_year", "fct_county_year", "fct_state_service_year")
    return (
        *(Join(f"gld_medicare.{t}", "gld_medicare.dim_drug", "drug_id") for t in drugs),
        *(Join(f"gld_medicare.{t}", "gld_us_banks.dim_state", "state_code") for t in states),
        Join("gld_medicare.fct_county_year", "gld_us_counties.dim_county", "county_code"),
    )


pipeline = Pipeline(
    name="medicare_medallion",
    title="US Medicare and Medicaid: Bronze → Silver → Gold",
    description="Loads what the health insurance of the US government spends: on each drug by year, maker and program, "
    "with the newest quarters, and on the care of people in each state and county since 2014, by kind of care, with "
    "hospital stays, readmissions and visits to emergency rooms.",
    domain="medicare",
    example="Which drugs does Medicare spend the most on?",
    refresh=Refresh("0 10 * * 3"),
    headlines=(
        Headline(
            "Spending of Medicare on drugs from the pharmacy (Part D)",
            "gld_medicare.fct_program_year",
            "spending_usd",
            "year",
            "USD",
            f"program = '{source.PART_D}'",
        ),
        Headline(
            "What Medicare pays for the care of a person in a year",
            "gld_medicare.fct_year",
            "per_person_usd",
            "year",
            "USD",
            "age_group = 'All'",
        ),
    ),
    joins=_joins(),
    topics=(
        "medicare",
        "medicaid",
        "medicare advantage",
        "drug prices",
        "drug spending",
        "prescription drug",
        "prescription drugs",
        "medicine",
        "medicines",
        "health insurance",
        "health care spending",
        "hospital stays",
        "emergency room",
        "readmission",
        "readmissions",
    ),
    steps=[
        Step("ingest", "Download the editions that are new", ingest, [SOURCE], [DRUGS_RAW, REGIONS_RAW]),
        Step(
            "refine",
            "Check each row, and that the parts add up to the whole",
            refine,
            [DRUGS_RAW, REGIONS_RAW],
            [DRUGS, REGIONS, SERVICES, REJECTS],
        ),
        Step("build_gold", "Build drugs and all figures", build_gold, [DRUGS, REGIONS, SERVICES], list(GOLD)),
    ],
)
