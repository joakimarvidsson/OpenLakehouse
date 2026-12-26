"""Weather medallion pipeline: real daily measurements of US cities, NOAA → Bronze → Silver → Gold (ADR-0115).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_weather.daily_raw``            rows as delivered, as text, with ingestion metadata (append-only)
* ``slv_weather.daily_observations``   typed values in metric units, one row for each station and day
* ``slv_weather.stations``             name and position of each station, as last delivered
* ``slv_weather.daily_rejects``        values that were set aside, with the reason
* ``gld_weather.dim_location``         where each station is: city, state, region, position, height
* ``gld_weather.fct_daily_weather``    the weather of each day and location; joins to the dimension on ``location_id``

NOAA corrects values for weeks, so a run may load days again: Silver keeps the newest delivery. It reads the Bronze
rows that arrived after its watermark, and Gold is rebuilt from Silver.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import (
    DataQualityError,
    Join,
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.expressions import And, GreaterThanOrEqual, LessThanOrEqual
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import YearTransform
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .places import CITIES
from .rules import LOCATION_CONTRACT, SILVER_CONTRACT
from .transforms import LOCATION_SQL, ROW_REJECTS_SQL, ROWS_SQL, STATIONS_SQL, WEATHER_SQL, silver_sql, values_sql

BRONZE = "brz_weather.daily_raw"
SILVER = "slv_weather.daily_observations"
STATIONS = "slv_weather.stations"
REJECTS = "slv_weather.daily_rejects"
DIM_LOCATION = "gld_weather.dim_location"
WEATHER = "gld_weather.fct_daily_weather"
SOURCE = "https://www.ncei.noaa.gov/access/services/data/v1/daily-summaries"
CREDIT = "Source: NOAA National Centers for Environmental Information, GHCN-Daily (public domain)"
WATERMARK = "olh.watermark.bronze_ingested_at"
MAX_DAYS = 366 * 30

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_DAY: Column = ("observed_on", DateType(), "Day of the measurements, in the local time of the station")
_VALUES: list[Column] = [
    ("tmax_c", DoubleType(), "Highest temperature of the day, °C"),
    ("tmin_c", DoubleType(), "Lowest temperature of the day, °C"),
    ("precipitation_mm", DoubleType(), "Rain and melted snow, mm"),
    ("snowfall_mm", DoubleType(), "New snow, mm"),
    ("snow_depth_mm", DoubleType(), "Snow on the ground, mm"),
    ("wind_avg_ms", DoubleType(), "Average wind speed, metres a second"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _by_year(field: int) -> PartitionSpec:
    return PartitionSpec(PartitionField(source_id=field, field_id=1000, transform=YearTransform(), name="year"))


BRONZE_SCHEMA = _schema(
    [(c.lower(), StringType(), "As delivered") for c in source.COLUMNS] + [("_source", StringType(), CREDIT), *_META]
)
SILVER_SCHEMA = _schema([("location_id", StringType(), "NOAA station"), _DAY, *_VALUES, *_META], key=2)
STATIONS_SCHEMA = _schema(
    [
        ("location_id", StringType(), "NOAA station"),
        ("name", StringType(), "Name as delivered"),
        ("latitude", DoubleType(), "Degrees north"),
        ("longitude", DoubleType(), "Degrees east"),
        ("elevation_m", DoubleType(), "Height above the sea, metres"),
        *_META,
    ],
    key=1,
)
REJECTS_SCHEMA = _schema(
    [
        ("location_id", StringType(), "Station as delivered"),
        ("observed_on", StringType(), "Day as delivered"),
        ("element", StringType(), "Which measurement, in NOAA's short names. Empty: the whole row"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
LOCATION_SCHEMA = _schema(
    [
        ("location_id", StringType(), "NOAA station. The key that fct_daily_weather joins to"),
        ("name", StringType(), "Name of the station"),
        ("city", StringType(), "City that the station stands for"),
        ("state_code", StringType(), "State where the station is, two letters"),
        ("state", StringType(), "State where the station is"),
        ("region", StringType(), "Region of the US Census Bureau: Northeast, Midwest, South or West"),
        ("division", StringType(), "Division of the US Census Bureau, a part of the region"),
        ("country", StringType(), "Country"),
        ("latitude", DoubleType(), "Degrees north"),
        ("longitude", DoubleType(), "Degrees east"),
        ("elevation_m", DoubleType(), "Height above the sea, metres"),
        ("first_day", DateType(), "First day with measurements"),
        ("last_day", DateType(), "Last day with measurements"),
        ("days", LongType(), "Days with measurements"),
    ],
    key=1,
)
WEATHER_SCHEMA = _schema(
    [
        ("location_id", StringType(), "Where: joins to dim_location"),
        _DAY,
        *_VALUES[:2],
        ("tmean_c", DoubleType(), "Middle of the highest and lowest temperature, °C"),
        ("temp_range_c", DoubleType(), "Highest minus lowest temperature, °C"),
        ("tmean_7d_c", DoubleType(), "Average of tmean_c over 7 days up to this one, when none is missing"),
        ("heating_degree_days", DoubleType(), "How far tmean_c is below 18 °C: what heating has to make up for"),
        ("cooling_degree_days", DoubleType(), "How far tmean_c is above 18 °C: what cooling has to make up for"),
        _VALUES[2],
        ("is_wet_day", BooleanType(), "At least 1 mm of precipitation"),
        *_VALUES[3:],
    ],
    key=2,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def stations(p: dict[str, Any]) -> list[str]:
    """The stations that a run asks for: those it names, or one for each city of ``places``."""
    given = [s.strip().upper() for s in (p.get("stations") or "").split(",") if s.strip()]
    wrong = [s for s in given if not source.STATION.fullmatch(s)]
    if wrong:
        raise ValueError(
            f"Not a station of the US government: {', '.join(wrong)[:200]}. "
            "Use GHCN-Daily ids that start with USW or USC"
        )
    return list(dict.fromkeys(given)) or list(CITIES)


def period(p: dict[str, Any], today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    end = dt.date.fromisoformat(p["end_date"]) if p.get("end_date") else (today or dt.datetime.now(dt.UTC).date())
    days = int(p["days"])
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"days must be from 1 to {MAX_DAYS}")
    start = dt.date.fromisoformat(p["start_date"]) if p.get("start_date") else end - dt.timedelta(days=days - 1)
    if start > end:
        raise ValueError("start_date is after end_date")
    if (end - start).days >= MAX_DAYS:
        raise ValueError(f"A run loads at most {MAX_DAYS} days")
    return start, end


def _check(p: dict[str, Any]) -> None:
    stations(p)
    period(p)


# ---------------------------------------------------------------------------------------------- steps
def ingest_bronze(ctx: StepContext) -> StepOutcome:
    ids, (start, end) = stations(ctx.params), period(ctx.params)
    ctx.log(f"Asking NOAA for {len(ids)} stations, {start} to {end}")
    rows = [r for part in source.fetch(get_settings().weather_url, ids, start, end) for r in part]
    if not ctx.quality(BRONZE, "the source has data for this period", bool(rows), len(rows), "> 0"):
        raise DataQualityError(f"NOAA has no data for these stations from {start} to {end}. It is some days behind")
    silent = sorted(set(ids) - {r["station"] for r in rows})
    ctx.quality(BRONZE, "every station has data", not silent, ", ".join(silent)[:400] or "all", "all", warn_only=True)
    ensure_namespace(ctx.catalog, "brz_weather", {"comment": f"Bronze: weather as delivered. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"Daily measurements as delivered. {CREDIT}"}
    )
    now = dt.datetime.now(dt.UTC)
    names = [c.lower() for c in source.COLUMNS]
    raw = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))
    data = (
        raw.append_column("_source", pa.array([SOURCE] * raw.num_rows))
        .append_column("_batch_id", pa.array([ctx.run_id] * raw.num_rows))
        .append_column("_ingested_at", pa.array([now] * raw.num_rows, pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    snapshot = ctx.catalog.load_table(BRONZE).current_snapshot().snapshot_id
    return StepOutcome(rows_in=raw.num_rows, rows_out=raw.num_rows, snapshot_id=snapshot)


def refine_silver(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_weather", {"comment": f"Silver: checked weather in metric units. {CREDIT}"})
    silver = ensure_table(
        ctx.catalog,
        SILVER,
        SILVER_SCHEMA,
        _by_year(2),
        properties={"comment": f"Checked daily measurements of each station. {CREDIT}"},
    )
    places = ensure_table(
        ctx.catalog, STATIONS, STATIONS_SCHEMA, properties={"comment": f"Where the stations are. {CREDIT}"}
    )
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Values that were set aside"})
    wm = silver.properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")

    con = duckdb.connect()
    con.register("batch", batch)
    con.execute(f"CREATE TABLE newest AS {ROWS_SQL}")
    con.execute(f"CREATE TABLE sorted AS {values_sql()}")
    good = con.execute(silver_sql()).to_arrow_table()
    bad = con.execute(f"""
        SELECT location_id, CAST(observed_on AS VARCHAR) AS observed_on, element, value, reason, _batch_id, _ingested_at
        FROM sorted WHERE reason IS NOT NULL UNION ALL BY NAME {ROW_REJECTS_SQL}""").to_arrow_table()
    total = con.execute("SELECT count(*) FROM sorted").fetchall()[0][0]
    rate = bad.num_rows / max(total, 1)
    if not ctx.quality(SILVER, "less than 5% of the values set aside", rate < 0.05, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {total} values broke a rule, so the source may have changed")
    if good.num_rows == 0:
        raise DataQualityError("no usable values in the new rows")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    newest = pc.max(good["observed_on"]).as_py()
    if not ctx.params.get("end_date"):
        behind = (dt.datetime.now(dt.UTC).date() - newest).days
        ctx.quality(SILVER, "newest day is at most 21 days old", behind <= 21, newest, "21 days", warn_only=True)

    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} values aside in {REJECTS}", "WARN")
    # Replace the loaded days and keep the other stations of these days, in one commit.
    first = pc.min(good["observed_on"]).as_py()
    con.register("good", good)
    con.register(
        "before", ctx.sql(f"SELECT * FROM {_t(SILVER)} WHERE observed_on BETWEEN DATE '{first}' AND DATE '{newest}'")
    )
    kept = con.execute("SELECT * FROM before ANTI JOIN good USING (location_id, observed_on)").to_arrow_table()
    silver.overwrite(
        pa.concat_tables([conform(good, silver), conform(kept, silver)]),
        overwrite_filter=And(
            GreaterThanOrEqual("observed_on", str(first)), LessThanOrEqual("observed_on", str(newest))
        ),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    con.register("known", ctx.sql(f"SELECT * FROM {_t(STATIONS)}"))
    con.execute(f"CREATE TABLE told AS {STATIONS_SQL}")
    now = con.execute(
        "SELECT * FROM told UNION ALL BY NAME SELECT * FROM known ANTI JOIN told USING (location_id) ORDER BY 1"
    ).to_arrow_table()
    places.overwrite(conform(now, places), snapshot_properties={"olh.run_id": ctx.run_id})
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(SILVER), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [SILVER, STATIONS, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        snapshot_id=ctx.catalog.load_table(SILVER).current_snapshot().snapshot_id,
        message=f"{good.num_rows} days of stations, {bad.num_rows} values set aside, newest day {newest}",
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_weather", {"comment": f"Gold: daily weather by location. {CREDIT}"})
    dim = ensure_table(
        ctx.catalog,
        DIM_LOCATION,
        LOCATION_SCHEMA,
        properties={"comment": f"Locations of the weather stations: city, state, region and position. {CREDIT}"},
    )
    fact = ensure_table(
        ctx.catalog,
        WEATHER,
        WEATHER_SCHEMA,
        _by_year(2),
        properties={"comment": f"Weather of each day and location. Join dim_location on location_id. {CREDIT}"},
    )
    con = duckdb.connect()
    con.register("silver", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("stations", ctx.sql(f"SELECT * FROM {_t(STATIONS)}"))
    con.register("cities", pa.table({"location_id": list(CITIES), "city": list(CITIES.values())}))
    con.register(
        "states",
        pa.Table.from_pylist(
            [dict(zip(("state_code", "state", "region", "division"), (c, *s), strict=True)) for c, s in STATES.items()]
        ),
    )
    locations = con.execute(LOCATION_SQL.format(stations="stations", silver="silver")).to_arrow_table()
    weather = con.execute(WEATHER_SQL.format(silver="silver")).to_arrow_table()
    con.register("locations", locations)
    con.register("weather", weather)
    n = con.execute("SELECT count(*) FROM silver").fetchall()[0][0]
    lost = con.execute("SELECT count(*) FROM weather ANTI JOIN locations USING (location_id)").fetchall()[0][0]
    checks = [
        ctx.quality(WEATHER, "one row for each row in Silver", weather.num_rows == n, weather.num_rows, n),
        ctx.quality(WEATHER, "every location_id is in dim_location", lost == 0, lost, 0),
    ]
    if not all(checks):
        raise DataQualityError("the facts and the locations do not fit together")
    validate(ctx, DIM_LOCATION, LOCATION_CONTRACT, locations)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its location in between.
    dim.overwrite(conform(locations, dim), snapshot_properties={"olh.run_id": ctx.run_id})
    fact.overwrite(conform(weather, fact), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, STATIONS], [DIM_LOCATION, WEATHER])
    return StepOutcome(
        rows_in=n,
        rows_out=weather.num_rows,
        snapshot_id=ctx.catalog.load_table(WEATHER).current_snapshot().snapshot_id,
        message=f"{locations.num_rows} locations",
    )


pipeline = Pipeline(
    name="weather_medallion",
    title="Weather: Bronze → Silver → Gold",
    description="Loads real daily weather of US cities from NOAA (public domain), checks it, and builds a location "
    "dimension and a daily fact table in Gold. Load a year once, then schedule it daily with days = 30, because NOAA "
    "is about ten days behind and corrects values later.",
    domain="weather",
    example="Which five cities had the most rain in the last 30 days of our weather data?",
    refresh=Refresh("0 6 * * *", params={"days": 30}),
    joins=(Join(WEATHER, DIM_LOCATION, "location_id"),),
    topics=("weather", "temperature", "rainfall", "rain", "snow", "precipitation", "noaa", "climate"),
    params=[
        Param("days", "integer", 365, "How many days to load, up to the end date"),
        Param("start_date", "date", None, "First day to load. Empty: as many days as above"),
        Param("end_date", "date", None, "Last day to load. Empty: today"),
        Param(
            "stations", "string", "", "GHCN-Daily ids of US stations, with commas. Empty: 52 cities in all 50 states"
        ),
    ],
    steps=[
        Step("ingest_bronze", "Download the measurements and append them", ingest_bronze, [SOURCE], [BRONZE]),
        Step(
            "refine_silver",
            "Check each value, set bad ones aside, convert to metric units",
            refine_silver,
            [BRONZE],
            [SILVER, STATIONS, REJECTS],
        ),
        Step(
            "build_gold",
            "Build the location dimension and the daily facts",
            build_gold,
            [SILVER, STATIONS],
            [DIM_LOCATION, WEATHER],
        ),
    ],
    validate=_check,
)
