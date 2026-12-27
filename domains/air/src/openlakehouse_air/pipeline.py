"""Air pipeline: the air quality of each county of the USA on each day since 1980, and its measuring stations → Bronze →
Silver → Gold (ADR-0184).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_air.days_raw``, ``monitors_raw``, ``stations_raw``   the kept columns as delivered, as text, a partition for
  each file
* ``slv_air.county_days``, ``monitor_years``, ``stations``   checked, with types and one unit for each pollutant
* ``gld_air.dim_station``           every measuring station with its place
* ``gld_air.dim_pollutant``         what each pollutant is, its unit and its limit
* ``gld_air.fct_county_day``        the air quality index of a county on a day
* ``gld_air.fct_county_year``, ``fct_state_year``   days of good and bad air
* ``gld_air.fct_station_year``      each pollutant at each station in a year, against the limit
* ``gld_air.fct_trend``             how a pollutant changed at stations that measured in all the years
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

KINDS = ("monitors", "days")  # the days of a year are stored last, so that a year stored in part is loaded again
RAW = {kind: f"brz_air.{kind}_raw" for kind in source.KINDS}
DAYS, MONITORS, STATIONS = "slv_air.county_days", "slv_air.monitor_years", "slv_air.stations"
STATION, POLLUTANT = "gld_air.dim_station", "gld_air.dim_pollutant"
COUNTY_DAY, COUNTY_YEAR = "gld_air.fct_county_day", "gld_air.fct_county_year"
STATE_YEAR, STATION_YEAR, TREND = "gld_air.fct_state_year", "gld_air.fct_station_year", "gld_air.fct_trend"
SOURCE = "https://aqs.epa.gov/aqsweb/airdata"
CREDIT = "Source: US Environmental Protection Agency, Air Quality System Data Mart"
TOGETHER = 5  # years in one file of a table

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


BY_FILE = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="part"))
RAW_SCHEMAS = {
    RAW[kind]: _schema(
        [
            ("part", _TEXT, "File it is from: the year, or all"),
            ("version", _TEXT, "When the file was changed"),
            *((ours, _TEXT, f"As delivered: {theirs}") for ours, theirs in details.columns.items()),
            *_META,
        ]
    )
    for kind, details in source.KINDS.items()
}

_COUNTY: Column = ("county_code", _TEXT, "Number of the county (FIPS), five digits. Joins to dim_county")
_STATE: Column = ("state_code", _TEXT, "State such as TX, DC or a territory such as PR. Joins to dim_state")
_YEAR: Column = ("year", _INT, "Year")
_WHOLE: Column = ("is_whole", _BOOL, "The source has the year to its end. Do not compare one that is not with others")
_POLLUTANT: Column = ("pollutant", _TEXT, f"One of {', '.join(sql.POLLUTANTS)}. Joins to dim_pollutant")
_STATION_ID: Column = ("station_id", _TEXT, "State, county and number of the station, such as 06-037-1103")
_AQI = "Air quality index: up to 50 good, up to 100 moderate, above that unhealthy, first for sensitive groups"
_COUNTY_DAY: list[Column] = [
    _COUNTY,
    ("day", _DATE, "Day"),
    _YEAR,
    _STATE,
    ("aqi", _INT, f"{_AQI}. Of the pollutant and station that were worst. Dust storms go far beyond 500"),
    ("category", _TEXT, f"One of: {', '.join(sql.CATEGORIES)}"),
    ("main_pollutant", _TEXT, "The pollutant that was worst: ozone, PM2.5, PM10, NO2 or CO. Joins to dim_pollutant"),
    ("station_id", _TEXT, "The station that was worst. Joins to dim_station"),
    ("stations", _INT, "Stations that reported in the county"),
]
_COUNTS: list[Column] = [
    ("days", _LONG, "Days on which a station of a county reported, one for each county and day"),
    ("good_days", _LONG, "Of these, with an index up to 50"),
    ("unhealthy_days", _LONG, "Of these, with an index above 100"),
    ("very_bad_days", _LONG, "Of these, with an index above 150: unhealthy for everybody"),
    ("unhealthy_pct", _NUM, "unhealthy_days, % of days. To compare places and years use this one"),
    ("unhealthy_ozone_days", _LONG, "Unhealthy days on which ozone was worst"),
    ("unhealthy_pm25_days", _LONG, "Unhealthy days on which fine particles were worst, often smoke. Since 1999"),
    ("highest_aqi", _INT, "Highest index of a day"),
    ("median_aqi", _NUM, "Index of the day in the middle"),
]
_LEVEL: Column = ("level", _NUM, "The figure of the year that the limit is about, see figure and unit in dim_pollutant")
_PLACE: list[Column] = [
    _STATION_ID,
    ("name", _TEXT, "Name of the station, or its city"),
    ("city", _TEXT, "City. Empty: not in a city"),
    ("county", _TEXT, "Name of the county"),
    _COUNTY,
    _STATE,
    ("state", _TEXT, "Name of the state"),
    ("metro_area", _TEXT, "Metropolitan area, if it is in one"),
    ("latitude", _NUM, "Empty: not known"),
    ("longitude", _NUM, "Empty: not known"),
    ("elevation_m", _INT, "Meters above the sea. Empty: 0 in the source, which is the sea or not known"),
    ("setting", _TEXT, f"One of {', '.join(sql.SETTINGS.values())}. Empty: not known"),
    ("land_use", _TEXT, "What is around it, such as residential, industrial or forest"),
    ("opened_on", _DATE, "Day on which it was set up"),
    ("closed_on", _DATE, "Day on which it was given up. Empty: still there"),
]
_MONITOR: list[Column] = [
    _STATION_ID,
    _POLLUTANT,
    _YEAR,
    _STATE,
    _COUNTY,
    _LEVEL,
    ("mean", _NUM, "Mean of the year, of the same hours or days as the level"),
    ("highest", _NUM, "Highest value of the year, of the same hours or days as the level"),
    ("highest_on", _DATE, "Day of the highest value"),
    ("days", _INT, "Days with enough values"),
    ("is_complete", _BOOL, "There were enough days in the year to compare it"),
]
SILVER: dict[str, tuple[Schema, str]] = {
    DAYS: (_schema([*_COUNTY_DAY, *_META], key=2), "Air quality index of each county and day"),
    MONITORS: (
        _schema(
            [
                *_MONITOR,
                ("parameter", _TEXT, "Number of the pollutant in the source"),
                ("poc", _INT, "Number of the monitor at the station"),
                ("duration", _TEXT, "How long a value was measured"),
                *_META,
            ]
        ),
        "Yearly figures of each monitor, with the days of smoke and dust",
    ),
    STATIONS: (_schema([*_PLACE, *_META], key=1), "Measuring stations, one row each"),
}
_NOT_EVERYWHERE = (
    "Only counties with a station are in it, and in the 1980s stations stood where the air was bad. Fine particles are "
    "measured since 1999. For how the air changed use fct_trend"
)
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            STATION,
            [
                *_PLACE,
                ("first_year", _INT, "First year with figures in fct_station_year"),
                ("last_year", _INT, "Last year with figures in fct_station_year"),
                ("pollutants", _TEXT, "What it measured in these years"),
            ],
            1,
            "Every place in the USA where air was ever measured for the EPA: name, city, county, state, coordinates, "
            "surroundings, and when",
            rules.STATION,
        ),
        (
            POLLUTANT,
            [
                _POLLUTANT,
                ("name", _TEXT, "Name"),
                ("unit", _TEXT, "Unit of all its figures"),
                ("figure", _TEXT, "What the level of a year is"),
                ("limit_value", _NUM, "National limit of today"),
                ("comes_from", _TEXT, "Where it comes from"),
            ],
            1,
            "The seven air pollutants with a national limit in the USA",
            rules.POLLUTANT,
        ),
        (
            COUNTY_DAY,
            _COUNTY_DAY,
            2,
            f"Air quality index of each US county on each day since 1980. {_NOT_EVERYWHERE}",
            rules.COUNTY_DAY,
        ),
        (
            COUNTY_YEAR,
            [_COUNTY, _YEAR, _STATE, _WHOLE, *_COUNTS],
            2,
            f"Days of good and bad air by US county and year. {_NOT_EVERYWHERE}",
            rules.COUNTY_YEAR,
        ),
        (
            STATE_YEAR,
            [_STATE, _YEAR, _WHOLE, ("counties", _LONG, "Counties with a station"), *_COUNTS],
            2,
            f"Days of good and bad air by US state and year, one for each county and day. {_NOT_EVERYWHERE}",
            rules.STATE_YEAR,
        ),
        (
            STATION_YEAR,
            [
                _STATION_ID,
                _POLLUTANT,
                _YEAR,
                _STATE,
                _COUNTY,
                _WHOLE,
                _LEVEL,
                (
                    "above_limit",
                    _BOOL,
                    "The level is above the limit of today. Not a finding of the EPA, which looks at three years and "
                    "leaves out some days of smoke and dust. Empty for lead",
                ),
                *_MONITOR[6:],
            ],
            3,
            "Ozone, particles, NO2, SO2, CO and lead at each US station and year, against the limit of today. Compare "
            "only rows with is_complete",
            rules.STATION_YEAR,
        ),
        (
            TREND,
            [
                _POLLUTANT,
                (
                    "since",
                    _INT,
                    f"First year of the comparison: {', '.join(map(str, sql.TREND_YEARS))}. Choose one",
                ),
                _YEAR,
                ("stations", _LONG, "Stations, the same in all years of the comparison"),
                ("level", _NUM, "Mean of the levels of these stations"),
                (
                    "median_level",
                    _NUM,
                    "Level of the station in the middle. Use it for PM10 and lead, where a few places with dust storms "
                    "or metal works move the mean",
                ),
                ("change_pct", _NUM, "Change of the level since the first year, %"),
            ],
            3,
            "How US air changed, by pollutant: the mean of the same stations in every year since 1980, 1990, 2000, "
            "2010 or 2020. Never mix rows with another since. Close to what the EPA publishes",
            rules.TREND,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    first, newest = int(params.get("first_year") or source.FIRST_YEAR), (today or dt.datetime.now(dt.UTC).date()).year
    if not source.FIRST_YEAR <= first <= newest - 1:
        raise ValueError(f"first_year must be a year from {source.FIRST_YEAR} to {newest - 1}")
    return first


def _parts(ctx: StepContext, ident: str) -> dict[str, str]:
    """The version of each file in a table of Bronze."""
    rows = ctx.sql(f"SELECT DISTINCT part, version FROM {_t(ident)} ORDER BY 1")  # noqa: S608
    return {r["part"]: r["version"] for r in rows.to_pylist()}


def _store(ctx: StepContext, ident: str, part: str, version: str, rows: pa.Table) -> None:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in {"part": part, "version": version, "_batch_id": ctx.run_id, "_ingested_at": now}.items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    tbl = ctx.catalog.load_table(ident)
    tbl.overwrite(
        conform(rows, tbl), overwrite_filter=EqualTo("part", part), snapshot_properties={"olh.run_id": ctx.run_id}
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
    ensure_namespace(ctx.catalog, "brz_air", {"comment": f"Bronze: US air quality as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered, only the columns and figures that are used here. {CREDIT}"}
    for ident, schema in RAW_SCHEMAS.items():
        ensure_table(ctx.catalog, ident, schema, BY_FILE, properties=comment)
    url, newest, loaded = (
        get_settings().air_url.rstrip("/"),
        (today or dt.datetime.now(dt.UTC).date()).year,
        0,
    )
    known = {kind: _parts(ctx, ident) for kind, ident in RAW.items()}
    with source.client(transport) as http:
        for year in range(first_year(ctx.params, today), newest + 1):
            for kind in KINDS:
                # The files of a year come in the course of it.
                file = source.load(http, url, kind, year, known[kind].get(str(year)), year >= newest - 1, wait_s)
                if file is not None:
                    _store(ctx, RAW[kind], str(year), file.version, file.rows)
                    loaded += file.rows.num_rows
                    ctx.log(f"{year}, {kind}: {file.rows.num_rows} rows")
        if (file := source.load(http, url, "stations", known=known["stations"].get("all"), wait_s=wait_s)) is not None:
            _store(ctx, RAW["stations"], "all", file.version, file.rows)
            loaded += file.rows.num_rows
            ctx.log(f"{file.rows.num_rows} stations")
    ctx.lineage([SOURCE], list(RAW.values()))
    message = f"{loaded} rows" if loaded else "no file has changed"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def _raw(ctx: StepContext, con: duckdb.DuckDBPyConnection, kind: str, part: str) -> None:
    columns = ", ".join(source.KINDS[kind].columns)
    con.register(f"{kind}_raw", ctx.sql(f"SELECT part, {columns} FROM {_t(RAW[kind])} WHERE part = '{part}'"))  # noqa: S608


def _together(tables: Iterable[pa.Table]) -> Iterable[pa.Table]:
    """A few years at a time: a year for itself makes small files, all of them need a lot of memory."""
    waiting: list[pa.Table] = []
    for data in tables:
        waiting.append(data)
        if len(waiting) == TOGETHER:
            yield pa.concat_tables(waiting)
            waiting = []
    if waiting:
        yield pa.concat_tables(waiting)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_air", {"comment": f"Silver: checked US air quality. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        for ident, (schema, comment) in SILVER.items()
    }
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}

    def ready(con: duckdb.DuckDBPyConnection, query: str) -> pa.Table:
        return con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params=stamps,
        ).to_arrow_table()

    con = duckdb.connect()
    _raw(ctx, con, "stations", "all")
    stations = ready(con, sql.STATIONS_SQL)
    other_name: list[str] = []
    no_place: list[str] = []

    def days() -> Iterable[pa.Table]:
        for part in _parts(ctx, RAW["days"]):
            con = duckdb.connect()
            con.register("stations", stations)
            _raw(ctx, con, "days", part)
            con.execute(f"CREATE TABLE days AS {sql.DAYS_SQL}")
            ((renamed, lost, others),) = con.sql(
                "SELECT count(*) FILTER (category IS DISTINCT FROM their_category), "
                "count(*) FILTER (station_id NOT IN (SELECT station_id FROM stations)), "
                f"count(*) FILTER (year <> {part}) FROM days"
            ).fetchall()
            other_name.extend([part] * bool(renamed or others))
            no_place.extend([part] * bool(lost))
            yield ready(con, "SELECT * EXCLUDE (their_category) FROM days ORDER BY day, county_code")
        # The commit is not made if this stops.
        if not ctx.quality(DAYS, "the index fits to its category and year", not other_name, other_name, "no year"):
            raise DataQualityError(f"The index of {other_name} does not fit to the categories of the source any more")
        if not ctx.quality(DAYS, "each station has a place", not no_place, no_place, "no year"):
            raise DataQualityError(f"The days of {no_place} name stations that are not in the file of stations")

    def monitors() -> Iterable[pa.Table]:
        for part in _parts(ctx, RAW["monitors"]):
            con = duckdb.connect()
            _raw(ctx, con, "monitors", part)
            yield ready(con, sql.MONITORS_SQL)

    counts = {
        DAYS: _rebuild(ctx, tables[DAYS], _together(days())),
        MONITORS: _rebuild(ctx, tables[MONITORS], _together(monitors())),
        STATIONS: _rebuild(ctx, tables[STATIONS], [stations]),
    }
    ctx.lineage(list(RAW.values()), list(SILVER))
    return StepOutcome(
        rows_in=sum(counts.values()),
        rows_out=sum(counts.values()),
        message=f"{counts[DAYS]} county days, {counts[MONITORS]} monitor years, {counts[STATIONS]} stations",
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_air", {"comment": f"Gold: air quality in the USA. {CREDIT}"})
    (newest_day,) = ctx.sql(f"SELECT max(day) AS day FROM {_t(DAYS)}")["day"].to_pylist()  # noqa: S608
    newest = newest_day.year if (newest_day.month, newest_day.day) == (12, 31) else newest_day.year - 1
    con = duckdb.connect()
    for name, ident in {"monitors": MONITORS, "stations": STATIONS}.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    ready = {STATION: con.sql(sql.STATION_SQL.format(stations="stations", monitors="monitors")).to_arrow_table()}
    ready[STATION_YEAR] = con.sql(sql.STATION_YEAR_SQL.format(monitors="monitors", newest=newest)).to_arrow_table()
    con.register("station_year", ready[STATION_YEAR])
    ready[TREND] = con.sql(sql.TREND_SQL.format(station_year="station_year")).to_arrow_table()
    ready[POLLUTANT] = pa.Table.from_pylist(
        [
            {
                "pollutant": key,
                "name": p.name,
                "unit": p.unit,
                "figure": p.figure,
                "limit_value": None if p.limit is None else float(p.limit),
                "comes_from": p.comes_from,
            }
            for key, p in sql.POLLUTANTS.items()
        ]
    )
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        for ident, (schema, comment, _) in GOLD.items()
    }
    columns = ", ".join(name for name, _, _ in _COUNTY_DAY)
    years = [r["year"] for r in ctx.sql(f"SELECT DISTINCT year FROM {_t(DAYS)} ORDER BY 1").to_pylist()]  # noqa: S608
    by_year: dict[str, list[pa.Table]] = {COUNTY_YEAR: [], STATE_YEAR: []}

    def days() -> Iterable[pa.Table]:
        for start in range(0, len(years), TOGETHER):
            some = years[start : start + TOGETHER]
            data = ctx.sql(
                f"SELECT {columns} FROM {_t(DAYS)} WHERE year BETWEEN {some[0]} AND {some[-1]} "  # noqa: S608
                "ORDER BY day, county_code"
            )
            validate(ctx, COUNTY_DAY, rules.COUNTY_DAY, data)
            con.register("days", data)
            for ident, query in ((COUNTY_YEAR, sql.COUNTY_YEAR_SQL), (STATE_YEAR, sql.STATE_YEAR_SQL)):
                by_year[ident].append(con.sql(query.format(days="days", whole=f"year <= {newest}")).to_arrow_table())
            yield data
        for ident, parts in by_year.items():
            ready[ident] = pa.concat_tables(parts)
        for ident, data in ready.items():
            validate(ctx, ident, GOLD[ident][2], data)

    # Everything is checked before the first table changes.
    total = _rebuild(ctx, tables[COUNTY_DAY], days())
    for ident, data in ready.items():
        tables[ident].overwrite(conform(data, tables[ident]), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER), list(GOLD))
    return StepOutcome(
        rows_in=total,
        rows_out=total + sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTY_DAY).current_snapshot().snapshot_id,
        message=f"{total} county days to {newest_day}, {ready[STATION].num_rows} stations",
    )


pipeline = Pipeline(
    name="air_medallion",
    title="US air quality: Bronze → Silver → Gold",
    description="Loads the air quality index of each county of the USA on each day since 1980, 12 million, the yearly "
    "figures of ozone, fine and coarse particles, NO2, SO2, CO and lead at each station, and the place of all 21,000 "
    "measuring stations. Builds days of good and bad air by county and state, levels against the limits, and how the "
    "air changed at the same stations in Gold.",
    domain="air",
    example="Which counties had the most days of unhealthy air last year?",
    refresh=Refresh("10 9 * * 4"),
    headlines=(
        Headline(
            "Fine particles in US air, mean of the year",
            TREND,
            "level",
            "year",
            "µg/m³",
            "pollutant = 'PM2.5' AND since = 2020",
        ),
    ),
    joins=(
        Join(COUNTY_DAY, STATION, "station_id"),
        Join(COUNTY_DAY, "gld_us_counties.dim_county", "county_code"),
        Join(COUNTY_YEAR, "gld_us_counties.dim_county", "county_code"),
        Join(STATE_YEAR, "gld_us_banks.dim_state", "state_code"),
        Join(STATION_YEAR, STATION, "station_id"),
        Join(STATION_YEAR, POLLUTANT, "pollutant"),
        Join(TREND, POLLUTANT, "pollutant"),
        Join(STATION, "gld_us_counties.dim_county", "county_code"),
    ),
    topics=(
        "air quality",
        "air pollution",
        "clean air",
        "bad air",
        "unhealthy air",
        "polluted air",
        "aqi",
        "air quality index",
        "ozone",
        "smog",
        "pm2.5",
        "pm10",
        "fine particles",
        "particulate matter",
        "wildfire smoke",
        "smoke",
        "nitrogen dioxide",
        "no2",
        "sulfur dioxide",
        "so2",
        "carbon monoxide",
        "lead in the air",
        "air monitor",
        "air monitors",
        "measuring stations",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First year to load, 1980 or later. Files that did not change are not loaded again",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], list(RAW.values())),
        Step(
            "refine",
            "Give types and one unit to each pollutant, check index, category and station of each day",
            refine,
            list(RAW.values()),
            list(SILVER),
        ),
        Step("build_gold", "Build stations, days, years and trends", build_gold, list(SILVER), list(GOLD)),
    ],
)
