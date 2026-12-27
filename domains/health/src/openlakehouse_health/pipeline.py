"""Health pipeline: the health of the adults of each county of the USA, what people die of, and deaths from drug
overdoses by month → Bronze → Silver → Gold (ADR-0189).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_health.county_measures_raw``, ``overdoses_raw``, ``county_overdoses_raw``, ``death_rates_raw``   as delivered
* ``slv_health.county_measures``, ``usa_measures``, ``overdoses``, ``county_overdoses``, ``death_rates``   with types
* ``gld_health.dim_county``, ``dim_measure``, ``dim_drug``, ``dim_cause``
* ``gld_health.fct_county_measure``, ``fct_state_measure``   share of adults with an illness, habit or need
* ``gld_health.fct_usa_overdose_month``, ``fct_state_overdose_month``, ``fct_county_overdose_month``   12 months each
* ``gld_health.fct_usa_death_rate``, ``fct_state_death_rate``   deaths for each 100,000 people, by cause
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

RAW = {kind: f"brz_health.{kind}_raw" for kind in source.KINDS}
MEASURES, USA_MEASURES = "slv_health.county_measures", "slv_health.usa_measures"
OVERDOSES, COUNTY_OVERDOSES = "slv_health.overdoses", "slv_health.county_overdoses"
RATES = "slv_health.death_rates"
COUNTY, MEASURE = "gld_health.dim_county", "gld_health.dim_measure"
DRUG, CAUSE = "gld_health.dim_drug", "gld_health.dim_cause"
COUNTY_MEASURE, STATE_MEASURE = "gld_health.fct_county_measure", "gld_health.fct_state_measure"
USA_OVERDOSE, STATE_OVERDOSE = "gld_health.fct_usa_overdose_month", "gld_health.fct_state_overdose_month"
COUNTY_OVERDOSE = "gld_health.fct_county_overdose_month"
USA_RATE, STATE_RATE = "gld_health.fct_usa_death_rate", "gld_health.fct_state_death_rate"
SOURCE = "https://data.cdc.gov"
CREDIT = "Source: Centers for Disease Control and Prevention (CDC)"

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


RAW_SCHEMAS = {
    RAW[kind]: _schema(
        [
            ("dataset", _TEXT, "Data set it is from, and the year of the release"),
            ("version", _TEXT, "When the data set was changed"),
            *((name, _TEXT, "As delivered") for name in details.columns.split()),
            *_META,
        ]
    )
    for kind, details in source.KINDS.items()
}

_COUNTY: Column = ("county_code", _TEXT, "Number of the county (FIPS), five digits. Joins to dim_county")
_STATE: Column = ("state_code", _TEXT, "State such as TX or DC. Joins to dim_state")
_PLACE: Column = ("place", _TEXT, "County and state, such as Travis, Texas")
_MEASURE: Column = ("measure", _TEXT, "Such as diabetes, obesity, smoking or uninsured. Joins to dim_measure")
_YEAR: Column = ("year", _INT, "Year of the survey")
_MONTH: Column = ("month_end", _DATE, "Last day of the 12 months that are counted. Never add months up")
_DRUG: Column = ("drug", _TEXT, f"One of {', '.join(sql.DRUGS)}. Joins to dim_drug. Never add drugs up")
_CAUSE: Column = ("cause", _TEXT, "Such as Heart disease, Cancer or Suicide. Joins to dim_cause")
_QUARTER: Column = ("quarter_end", _DATE, "Last day of the 12 months that are counted")
_PCT: Column = (
    "pct",
    _NUM,
    "Share of adults, %, as if all places had people of the same ages. To compare places use this one",
)
_CRUDE: Column = ("crude_pct", _NUM, "Share of the adults who live there, %, whatever their age")
_ABOVE: Column = ("above_mean", _NUM, "pct minus mean_pct of dim_measure, the mean of all adults, percentage points")
_RANK: Column = ("rank_highest", _LONG, "1 is the highest share, whether that is good or bad")
_BEFORE: list[Column] = [
    ("deaths_year_before", _LONG, "Deaths in the 12 months before"),
    ("change_pct", _NUM, "Change against the 12 months before, %"),
]
_PENDING: Column = ("pending_pct", _NUM, "Deaths of any cause that are still being looked into, %")
_DEATHS: list[Column] = [
    ("deaths", _LONG, "Deaths in 12 months, with the estimate of the CDC for those that are not reported yet"),
    ("reported_deaths", _LONG, "Of these, reported so far. The newest months are always too low"),
]
_ADJUSTED: Column = ("adjusted_rate", _NUM, "Deaths for each 100,000 people, as if ages were the same everywhere")
_CRUDE_RATE: Column = ("crude_rate", _NUM, "Deaths for each 100,000 people")
_BEFORE_RATE: Column = ("rate_year_before", _NUM, "Rate of a year before, of the same kind")
_NEWEST: Column = ("is_newest", _BOOL, "The newest quarter for this cause and these people. Some causes come later")

SILVER: dict[str, tuple[Schema, str]] = {
    MEASURES: (
        _schema(
            [
                _COUNTY,
                _MEASURE,
                _YEAR,
                _STATE,
                ("state", _TEXT, "Name of the state"),
                ("county", _TEXT, "Name of the county"),
                ("title", _TEXT, "Short name of the measure"),
                ("description", _TEXT, "Whole name of the measure"),
                ("category", _TEXT, "Kind of measure"),
                _PCT,
                ("low_pct", _NUM, "pct is with 95% certainty not below it"),
                ("high_pct", _NUM, "pct is with 95% certainty not above it"),
                _CRUDE,
                ("population", _LONG, "People"),
                ("adults", _LONG, "People aged 18 or older"),
                ("latitude", _NUM, "Middle of the county"),
                ("longitude", _NUM, "Middle of the county"),
                *_META,
            ],
            key=2,
        ),
        "Health measures of each county, one row for each",
    ),
    USA_MEASURES: (
        _schema(
            [
                _MEASURE,
                ("usa_pct", _NUM, "Share of adults of the USA, %, by age as in 2000"),
                ("usa_crude_pct", _NUM, "Share of adults of the USA, %"),
                *_META,
            ],
            key=1,
        ),
        "Health measures of the country",
    ),
    OVERDOSES: (
        _schema(
            [
                ("area_code", _TEXT, "State, US for the country, or YC for New York City, which is not in NY here"),
                _MONTH,
                _DRUG,
                ("area", _TEXT, "Name"),
                ("reported_deaths", _LONG, "Reported so far. Empty: 1 to 9, or too little is known about the drugs"),
                ("estimated_deaths", _LONG, "With the estimate for those that are not reported yet"),
                _PENDING,
                ("note", _TEXT, "Note of the source"),
                *_META,
            ],
            key=3,
        ),
        "Deaths from drug overdoses in 12 months by state",
    ),
    COUNTY_OVERDOSES: (
        _schema(
            [
                _COUNTY,
                _MONTH,
                _STATE,
                ("county", _TEXT, "Name of the county"),
                ("state", _TEXT, "Name of the state"),
                ("deaths", _LONG, "Deaths reported in 12 months. Empty: 1 to 9, or not known"),
                ("is_1_to_9", _BOOL, "The source keeps the number back because it is 1 to 9"),
                *_META,
            ],
            key=2,
        ),
        "Deaths from drug overdoses in 12 months by county",
    ),
    RATES: (
        _schema(
            [
                _CAUSE,
                _QUARTER,
                ("breakdown", _TEXT, "everybody, sex, age or state"),
                ("people", _TEXT, "Who: everybody, women, men, an age or a state"),
                ("state_code", _TEXT, "State. Empty for the country"),
                _ADJUSTED,
                _CRUDE_RATE,
                *_META,
            ],
            key=4,
        ),
        "Death rates of 12 months by cause, sex, age and state",
    ),
}
_MODELLED = (
    "The CDC works these shares out from a telephone survey of the state and the people of the county: they show where "
    "an illness is common, not what a county did about it. Do not compare them with older releases"
)
_YEAR_LONG = "Each row counts 12 months, so compare a month with the same month of another year and never add them up"
# Table: columns, how many of them are the key, comment, contract, query
GOLD: dict[str, tuple[Schema, str, Any, str]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract, query)
    for ident, columns, key, comment, contract, query in (
        (
            COUNTY,
            [
                _COUNTY,
                _PLACE,
                ("county", _TEXT, "Name of the county"),
                _STATE,
                ("state", _TEXT, "Name of the state"),
                ("population", _LONG, "People"),
                ("adults", _LONG, "People aged 18 or older"),
                ("latitude", _NUM, "Middle of the county"),
                ("longitude", _NUM, "Middle of the county"),
                (
                    "has_measures",
                    _BOOL,
                    "A county of today. False: one of before, only in fct_county_overdose_month, such as "
                    "those of Connecticut",
                ),
            ],
            1,
            "Counties of the USA with people and coordinates",
            rules.COUNTY,
            sql.COUNTY_SQL,
        ),
        (
            MEASURE,
            [
                _MEASURE,
                ("title", _TEXT, "Short name, such as Diabetes"),
                ("description", _TEXT, "Whole name"),
                ("category", _TEXT, "Health Outcomes, Health Risk Behaviors, Prevention, Disability and others"),
                ("better", _TEXT, "Whether a high or a low share is better. Empty: neither"),
                ("share_of", _TEXT, "Whose share it is: adults, or some of them"),
                _YEAR,
                (
                    "usa_pct",
                    _NUM,
                    "Share in the USA as asked in the survey, %, as if ages were those of the year 2000. The shares of "
                    "counties are estimates and can be a little higher or lower all together",
                ),
                ("usa_crude_pct", _NUM, "Share in the USA, %"),
                ("counties", _LONG, "Counties with the measure"),
                ("mean_pct", _NUM, "Mean of the counties by the number of adults, %. Compare a place with this one"),
                ("median_pct", _NUM, "Share in the county in the middle, %"),
                ("states", _LONG, "States with the measure, with DC up to 51. The others did not ask"),
            ],
            1,
            "The 40 health measures: illnesses, habits, checkups, disabilities and needs, with the share in the USA",
            rules.MEASURE,
            sql.MEASURE_SQL,
        ),
        (
            COUNTY_MEASURE,
            [
                _COUNTY,
                _MEASURE,
                _PLACE,
                _YEAR,
                _STATE,
                _PCT,
                ("low_pct", _NUM, "pct is with 95% certainty not below it"),
                ("high_pct", _NUM, "pct is with 95% certainty not above it"),
                _CRUDE,
                _ABOVE,
                _RANK,
                ("counties", _LONG, "Counties with the measure"),
            ],
            2,
            "Share of adults with an illness, habit, checkup, disability or need, by US county: diabetes, obesity, "
            f"smoking, depression, insurance and 35 more. {_MODELLED}",
            rules.COUNTY_MEASURE,
            sql.COUNTY_MEASURE_SQL,
        ),
        (
            STATE_MEASURE,
            [
                _STATE,
                _MEASURE,
                _YEAR,
                _PCT,
                _CRUDE,
                _ABOVE,
                _RANK,
                ("states", _LONG, "States with the measure"),
                ("counties", _LONG, "Counties of the state that are in it"),
            ],
            2,
            f"The same by state: the mean of its counties by the number of adults. {_MODELLED}",
            rules.STATE_MEASURE,
            sql.STATE_MEASURE_SQL,
        ),
        (
            DRUG,
            [
                _DRUG,
                ("title", _TEXT, "Name"),
                ("description", _TEXT, "What is in it"),
            ],
            1,
            "Drugs in deaths from overdoses. A death with two drugs counts for both, so drugs add up to more than any",
            rules.DRUG,
            "",
        ),
        (
            USA_OVERDOSE,
            [
                _MONTH,
                _DRUG,
                *_DEATHS,
                *_BEFORE,
                ("pct_of_all", _NUM, "Share of all deaths from an overdose in which the drug was found, %"),
                _PENDING,
            ],
            2,
            f"Deaths from drug overdoses in the USA since 2015, by month and drug. {_YEAR_LONG}",
            rules.USA_OVERDOSE,
            sql.USA_OVERDOSE_SQL,
        ),
        (
            STATE_OVERDOSE,
            [
                (
                    "state_code",
                    _TEXT,
                    "State, DC, or PR for Puerto Rico. New York has its city in it. Joins to dim_state",
                ),
                _MONTH,
                _DRUG,
                *_DEATHS,
                *_BEFORE,
                _PENDING,
            ],
            3,
            f"Deaths from drug overdoses by US state since 2015, by month and drug. {_YEAR_LONG}. A drug is missing "
            "where fewer than 10 people died or the state did not name the drugs often enough",
            rules.OVERDOSE,
            sql.OVERDOSE_SQL,
        ),
        (
            COUNTY_OVERDOSE,
            [
                _COUNTY,
                _MONTH,
                _PLACE,
                _STATE,
                ("deaths", _LONG, "Deaths reported in 12 months, by where people lived. Empty: 1 to 9"),
                ("is_1_to_9", _BOOL, "The source keeps the number back because it is 1 to 9, to protect people"),
                *_BEFORE,
            ],
            2,
            f"Deaths from drug overdoses by US county since 2020, by month. {_YEAR_LONG}. These are counts, not rates: "
            "a large county has more",
            rules.COUNTY_OVERDOSE,
            sql.COUNTY_OVERDOSE_SQL,
        ),
        (
            CAUSE,
            [
                _CAUSE,
                ("part_of", _TEXT, "Causes that count the same deaths. Empty: it is in no other cause of the list"),
                ("newest_quarter", _DATE, "Newest quarter with a rate"),
            ],
            1,
            "Causes of death. All causes has every death",
            rules.CAUSE,
            "",
        ),
        (
            USA_RATE,
            [
                _CAUSE,
                _QUARTER,
                ("breakdown", _TEXT, "everybody, sex or age. Choose one"),
                ("people", _TEXT, f"everybody, women, men, or an age: {', '.join(sql.AGES.values())}"),
                _ADJUSTED,
                _CRUDE_RATE,
                _BEFORE_RATE,
                _NEWEST,
            ],
            4,
            "What people in the USA die of, by cause, sex and age: deaths for each 100,000 people in 12 months. An age "
            "has only a crude rate",
            rules.RATE,
            sql.RATE_SQL,
        ),
        (
            STATE_RATE,
            [
                _STATE,
                _CAUSE,
                _QUARTER,
                _ADJUSTED,
                _CRUDE_RATE,
                _BEFORE_RATE,
                ("rank_highest", _LONG, "1 is the state where the most die of it"),
                _NEWEST,
            ],
            3,
            "What people die of in each US state: deaths for each 100,000 people in 12 months, by where they lived. "
            "Compare states with adjusted_rate",
            rules.STATE_RATE,
            sql.STATE_RATE_SQL,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _known(ctx: StepContext, ident: str) -> tuple[str, str] | None:
    """Data set and version that a table of Bronze has."""
    rows = ctx.sql(f"SELECT dataset, version FROM {_t(ident)} LIMIT 1").to_pylist()  # noqa: S608
    return (rows[0]["dataset"], rows[0]["version"]) if rows else None


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_health", {"comment": f"Bronze: US health data as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered, only the columns that are used here. {CREDIT}"}
    url, loaded = get_settings().cdc_url.rstrip("/"), 0
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    with source.client(transport) as http:
        for kind, ident in RAW.items():
            tbl = ensure_table(ctx.catalog, ident, RAW_SCHEMAS[ident], properties=comment)
            found = source.load(http, url, kind, _known(ctx, ident), wait_s)
            if found is None:
                continue
            rows = found.rows
            stamps = {"dataset": found.dataset, "version": found.version, "_batch_id": ctx.run_id, "_ingested_at": now}
            for name, value in stamps.items():
                rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
            tbl.overwrite(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
            loaded += rows.num_rows
            ctx.log(f"{found.dataset}: {rows.num_rows} rows, changed on {found.version}")
    ctx.lineage([SOURCE], list(RAW.values()))
    message = f"{loaded} rows" if loaded else "no data set has changed"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_health", {"comment": f"Silver: checked US health data. {CREDIT}"})
    con = duckdb.connect()
    for kind, ident in RAW.items():
        columns = ", ".join(source.KINDS[kind].columns.split())
        con.register(f"{kind}_raw", ctx.sql(f"SELECT {columns} FROM {_t(ident)}"))  # noqa: S608
    known = [theirs for theirs, _, _ in sql.DRUGS.values()] + list(sql.OTHER_INDICATORS)
    lost = [name for (name,) in con.sql("SELECT DISTINCT indicator FROM overdoses_raw").fetchall() if name not in known]
    if not ctx.quality(OVERDOSES, "every indicator is known", not lost, lost, "none"):
        raise DataQualityError(f"The deaths from overdoses have indicators that are not known: {lost}")
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}
    counts = {}
    for ident, query in (
        (MEASURES, sql.MEASURES_SQL),
        (USA_MEASURES, sql.USA_SQL),
        (OVERDOSES, sql.OVERDOSES_SQL),
        (COUNTY_OVERDOSES, sql.COUNTY_OVERDOSES_SQL),
        (RATES, sql.RATES_SQL),
    ):
        schema, comment = SILVER[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        data = con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params=stamps,
        ).to_arrow_table()
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        counts[ident] = data.num_rows
    ctx.lineage(list(RAW.values()), list(SILVER))
    return StepOutcome(
        rows_in=sum(counts.values()),
        rows_out=sum(counts.values()),
        message=f"{counts[MEASURES]} county measures, {counts[OVERDOSES]} rows of overdoses by state, "
        f"{counts[COUNTY_OVERDOSES]} by county, {counts[RATES]} death rates",
    )


def _check(ctx: StepContext, con: duckdb.DuckDBPyConnection, newest: dt.date) -> None:
    """Whether what is told of the country fits to what is told of its parts."""
    ((states, usa),) = con.sql(
        "SELECT (SELECT sum(deaths) FROM state_overdose WHERE drug = 'any' AND state_code <> 'PR' "
        f"AND month_end = DATE '{newest}'), (SELECT deaths FROM usa_overdose WHERE drug = 'any' "  # noqa: S608
        f"AND month_end = DATE '{newest}')"
    ).fetchall()
    states = states or 0
    # Only when all states are there: tests have a few.
    ((places,),) = con.sql(
        "SELECT count(DISTINCT state_code) FROM state_overdose WHERE drug = 'any' AND state_code <> 'PR'"
    ).fetchall()
    fits = places < len(sql.STATES) or abs(states / usa - 1) < 0.02
    if not ctx.quality(STATE_OVERDOSE, "the states add up to the country", fits, states, f"{usa}, 2% more or less"):
        raise DataQualityError(f"{states} people died of overdoses in all states, and {usa} in the country")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_health", {"comment": f"Gold: health in the USA. {CREDIT}"})
    con = duckdb.connect()
    names = {
        "measures": MEASURES,
        "usa": USA_MEASURES,
        "overdoses": OVERDOSES,
        "county_overdoses": COUNTY_OVERDOSES,
        "death_rates": RATES,
    }
    for name, ident in names.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    causes = con.sql(
        "SELECT cause, max(quarter_end) AS newest FROM death_rates "
        "WHERE coalesce(adjusted_rate, crude_rate) IS NOT NULL GROUP BY 1 ORDER BY 1"
    ).fetchall()
    made = {
        DRUG: pa.Table.from_pylist([{"drug": k, "title": t, "description": d} for k, (_, t, d) in sql.DRUGS.items()]),
        CAUSE: pa.Table.from_pylist(
            [{"cause": c, "part_of": sql.PART_OF.get(c), "newest_quarter": newest} for c, newest in causes]
        ),
    }
    ready = {
        ident: made[ident] if ident in made else con.sql(query.format_map({n: n for n in names})).to_arrow_table()
        for ident, (_, _, _, query) in GOLD.items()
    }
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    con.register("state_overdose", ready[STATE_OVERDOSE])
    con.register("usa_overdose", ready[USA_OVERDOSE])
    newest = max(ready[USA_OVERDOSE]["month_end"].to_pylist())
    _check(ctx, con, newest)
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER), list(GOLD))
    ((deaths,),) = con.sql(
        f"SELECT deaths FROM usa_overdose WHERE drug = 'any' AND month_end = DATE '{newest}'"  # noqa: S608
    ).fetchall()
    return StepOutcome(
        rows_in=con.sql("SELECT count(*) FROM measures").fetchall()[0][0],
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTY_MEASURE).current_snapshot().snapshot_id,
        message=f"{ready[MEASURE].num_rows} measures of {ready[COUNTY].num_rows} counties, {ready[CAUSE].num_rows} "
        f"causes of death, {deaths} deaths from overdoses in the 12 months to {newest:%B %Y}",
    )


_STATES = "gld_us_banks.dim_state"
pipeline = Pipeline(
    name="health_medallion",
    title="US health, causes of death and drug overdoses: Bronze → Silver → Gold",
    description="Loads 40 health measures of every county of the USA (diabetes, obesity, smoking, checkups, "
    "insurance and more), death rates by cause, sex, age and state, and deaths from drug overdoses by month, drug, "
    "state and county, from the Centers for Disease Control and Prevention. Builds them with ranks, changes and the "
    "place of each county in Gold.",
    domain="health",
    example="How did deaths from fentanyl change in the last year?",
    refresh=Refresh("10 10 * * 4"),
    headlines=(
        Headline(
            "Deaths from drug overdoses in the USA in 12 months",
            USA_OVERDOSE,
            "deaths",
            "month_end",
            "people",
            "drug = 'any'",
        ),
    ),
    joins=(
        Join(COUNTY_MEASURE, COUNTY, "county_code"),
        Join(COUNTY_MEASURE, MEASURE, "measure"),
        Join(COUNTY_OVERDOSE, COUNTY, "county_code"),
        Join(STATE_MEASURE, MEASURE, "measure"),
        Join(STATE_MEASURE, _STATES, "state_code"),
        Join(USA_OVERDOSE, DRUG, "drug"),
        Join(STATE_OVERDOSE, DRUG, "drug"),
        Join(STATE_OVERDOSE, _STATES, "state_code"),
        Join(USA_RATE, CAUSE, "cause"),
        Join(STATE_RATE, CAUSE, "cause"),
        Join(STATE_RATE, _STATES, "state_code"),
    ),
    topics=(
        "overdose",
        "overdoses",
        "fentanyl",
        "opioids",
        "drug deaths",
        "causes of death",
        "cause of death",
        "death rate",
        "death rates",
        "suicide",
        "suicides",
        "homicide",
        "diabetes",
        "obesity",
        "obese",
        "smoking",
        "smokers",
        "depression",
        "asthma",
        "cancer",
        "heart disease",
        "stroke",
        "high blood pressure",
        "loneliness",
        "public health",
        "health insurance",
        "uninsured",
    ),
    steps=[
        Step("ingest", "Download the data sets that changed", ingest, [SOURCE], list(RAW.values())),
        Step("refine", "Give every value its type, its place and its period", refine, list(RAW.values()), list(SILVER)),
        Step("build_gold", "Build measures, causes and overdoses with ranks", build_gold, list(SILVER), list(GOLD)),
    ],
)
