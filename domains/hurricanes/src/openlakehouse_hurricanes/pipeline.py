"""Hurricanes and tropical storms: National Hurricane Center → Bronze → Silver → Gold (ADR-0248).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_hurricanes.track_raw``     each place of each storm, as delivered
* ``slv_hurricanes.track``         typed, one row for each storm and time
* ``gld_hurricanes.dim_basin``     the oceans: Atlantic, eastern and central Pacific
* ``gld_hurricanes.fct_storm``     one row for each storm: strength, days, energy, and where it hit
* ``gld_hurricanes.fct_track``     where each storm was every six hours, and how strong
* ``gld_hurricanes.fct_landfall``  where storms came ashore, with state and country
* ``gld_hurricanes.fct_season``    storms, hurricanes and energy by ocean and year, against the normal
* ``gld_hurricanes.fct_us_state``  how often hurricanes hit each state of the USA, and the last one
"""

from __future__ import annotations

import datetime as dt
import itertools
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
from openlakehouse.pipelines.download import client
from openlakehouse.quality import validate
from pyiceberg.expressions import In
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    NestedField,
    StringType,
    TimestampType,
    TimestamptzType,
)

from . import coasts, rules, source
from . import transforms as sql
from .names import BASINS, NORMAL, STATUS, STORM

RAW, SILVER = "brz_hurricanes.track_raw", "slv_hurricanes.track"
BASIN, STORMS, TRACK = "gld_hurricanes.dim_basin", "gld_hurricanes.fct_storm", "gld_hurricanes.fct_track"
LANDFALL, SEASON, STATE = "gld_hurricanes.fct_landfall", "gld_hurricanes.fct_season", "gld_hurricanes.fct_us_state"
SOURCE = "https://www.nhc.noaa.gov/data/"
CREDIT = (
    "Source: NOAA National Hurricane Center, HURDAT2 and the best tracks of the newest season, public domain. This is "
    "not official information of the Center: places, categories and sums are worked out here"
)

PARTS = 12  # of the six hours between two places of a track, to find where it meets the coast

Column = tuple[str, Any, str]
_TEXT, _INT, _NUM, _YES = StringType(), IntegerType(), DoubleType(), BooleanType()
_DAY, _TIME = DateType(), TimestampType()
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
        ("file", _TEXT, "File it came from"),
        ("changed", _TEXT, "When the source wrote the file. It is read again when this changes"),
        ("storm_id", _TEXT, "Ocean, number and season, such as AL122005"),
        ("name", _TEXT, "Name in capitals, or UNNAMED"),
        ("observed_at", _TEXT, "Time in UTC: year, month, day, hour and minute"),
        ("record", _TEXT, "L: landfall. Other letters mark the peak and other times in between"),
        ("status", _TEXT, "Kind of storm, such as HU for a hurricane"),
        ("latitude", _TEXT, "Latitude with N or S"),
        ("longitude", _TEXT, "Longitude with W or E"),
        ("wind", _TEXT, "Strongest sustained wind, knots"),
        ("pressure", _TEXT, "Lowest pressure, hectopascal"),
        *_META,
    ]
)
_ID: Column = ("storm_id", _TEXT, "Storm: ocean, number and season, such as AL122005. Joins to fct_storm")
_AT: Column = ("observed_at", _TIME, "Time (UTC)")
_LAT: Column = ("latitude", _NUM, "Latitude")
_LON: Column = ("longitude", _NUM, "Longitude")
_KT: Column = ("wind_kt", _INT, "Strongest sustained wind (one minute), knots")
_HPA: Column = ("pressure_hpa", _INT, "Lowest pressure, hectopascal (millibar). Lower is stronger. Empty: not known")
_EARLY: Column = (
    "is_preliminary",
    _YES,
    "From the newest season, which the Center still corrects",
)
SILVER_SCHEMA = _schema(
    [
        _ID,
        _AT,
        ("name", _TEXT, "Name in capitals, or UNNAMED"),
        ("basin_code", _TEXT, "Ocean: AL, EP or CP"),
        ("season", _INT, "Season"),
        ("record", _TEXT, "L: landfall"),
        ("status", _TEXT, "Kind of storm, such as HU for a hurricane"),
        _LAT,
        _LON,
        _KT,
        _HPA,
        _EARLY,
        *_META,
    ],
    key=2,
)
_STORM: Column = ("storm", _TEXT, "Name with the season, such as Katrina (2005). Names are used again")
_SEASON: Column = ("season", _INT, "Year of the season")
_BASIN: Column = ("basin_code", _TEXT, "Ocean: AL, EP or CP. Joins to dim_basin")
_OCEAN: Column = ("basin", _TEXT, "Ocean: Atlantic, Eastern Pacific or Central Pacific")
_MPH: Column = ("wind_mph", _INT, "Strongest sustained wind, miles an hour, rounded to 5 as the Center does")
_KMH: Column = ("wind_kmh", _INT, "Strongest sustained wind, km an hour, rounded to 5")
_CATEGORY = "Saffir-Simpson category of the hurricane, 1 to 5. 0: weaker than a hurricane"
_KIND = "Major hurricane (category 3 to 5), Hurricane (1 and 2), Tropical storm or Tropical depression"
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            BASIN,
            [
                ("basin_code", _TEXT, "Code: AL, EP or CP"),
                _OCEAN,
                ("about", _TEXT, "Where it is, and since when there are records"),
            ],
            1,
            "Oceans with hurricanes of the National Hurricane Center. Typhoons of the western Pacific and cyclones of "
            "the Indian Ocean are not here",
            rules.BASIN,
        ),
        (
            STORMS,
            [
                ("storm_id", _TEXT, "Storm: ocean, number and season, such as AL122005"),
                _STORM,
                ("name", _TEXT, "Name without the season"),
                _SEASON,
                _BASIN,
                _OCEAN,
                ("category", _INT, f"Highest {_CATEGORY}"),
                ("strength", _TEXT, f"At its strongest: {_KIND}"),
                ("max_wind_kt", _INT, "Strongest sustained wind in its life, knots"),
                ("max_wind_mph", _INT, "The same, miles an hour"),
                ("max_wind_kmh", _INT, "The same, km an hour"),
                ("min_pressure_hpa", _INT, "Lowest pressure in its life, hectopascal. Empty: not known"),
                ("first_day", _DAY, "First day in the record"),
                ("last_day", _DAY, "Last day in the record"),
                ("days", _INT, "Days in the record"),
                ("energy", _NUM, "Accumulated cyclone energy (ACE): strength and time together, 10,000 square knots"),
                ("places_hit", _INT, "States and countries where it came ashore. 0: it stayed at sea"),
                ("landfall_places", _TEXT, "Their names in the order of time"),
                ("hit_usa", _YES, "It came ashore in a state of the USA, not only in Puerto Rico"),
                ("usa_states", _TEXT, "The states"),
                ("usa_category", _INT, "Highest category when it came ashore there. 0: weaker than a hurricane"),
                _EARLY,
            ],
            1,
            "Every hurricane, tropical storm and depression of the Atlantic since 1851 and of the eastern and central "
            "Pacific since 1949, one row for each: strength, days, and where it came ashore. For the strongest "
            "hurricanes, start here",
            rules.STORMS,
        ),
        (
            TRACK,
            [
                _ID,
                _AT,
                _STORM,
                _SEASON,
                _BASIN,
                _OCEAN,
                _LAT,
                _LON,
                ("kind", _TEXT, "What it was then, such as Hurricane, Tropical storm or Remnant low"),
                ("category", _INT, f"{_CATEGORY} at this time"),
                _KT,
                _MPH,
                _KMH,
                _HPA,
                _EARLY,
            ],
            2,
            "Tracks: where each hurricane and storm was every six hours, and how strong",
            rules.TRACK,
        ),
        (
            LANDFALL,
            [
                _ID,
                ("landfall_no", _INT, "First, second and so on of the storm"),
                _AT,
                ("year", _INT, "Year"),
                _STORM,
                _SEASON,
                _BASIN,
                _OCEAN,
                _LAT,
                _LON,
                ("place", _TEXT, "State of the USA, or country or island, such as Florida, Cuba or Guadeloupe"),
                ("state_code", _TEXT, "State of the USA, such as FL. Empty elsewhere. Joins to dim_state"),
                ("country_code", _TEXT, "Country of three letters, PRI for Puerto Rico. Joins to dim_country"),
                ("category", _INT, f"{_CATEGORY} when it came ashore"),
                ("strength", _TEXT, f"When it came ashore: {_KIND}"),
                _KT,
                _MPH,
                _KMH,
                _HPA,
                (
                    "is_worked_out",
                    _YES,
                    "The Center does not mark this one, as in the newest season. It is worked out from the track and "
                    "the coast, and can be wrong where a storm passed close by",
                ),
            ],
            2,
            "Landfalls: where hurricanes and tropical storms came ashore, when, and how strong. One storm can have "
            "several. Outside the USA the record is not complete before 1983",
            rules.LANDFALL,
        ),
        (
            SEASON,
            [
                _BASIN,
                _SEASON,
                _OCEAN,
                ("named_storms", _INT, "Tropical storms and hurricanes together"),
                ("hurricanes", _INT, "Hurricanes, category 1 to 5"),
                ("major_hurricanes", _INT, "Hurricanes of category 3 to 5"),
                ("category_5", _INT, "Hurricanes of category 5"),
                ("energy", _NUM, "Accumulated cyclone energy (ACE) of all storms, 10,000 square knots"),
                ("hurricanes_hit_usa", _INT, "Hurricanes that came ashore in a state of the USA as a hurricane"),
                ("major_hurricanes_hit_usa", _INT, "Those of category 3 to 5 when they came ashore there"),
                ("strongest_storm", _TEXT, "Storm with the strongest wind"),
                ("strongest_wind_mph", _INT, "Its sustained wind, miles an hour"),
                ("normal_named_storms", _NUM, f"Named storms in a mean year from {NORMAL[0]} to {NORMAL[1]}"),
                ("normal_hurricanes", _NUM, "Hurricanes in a mean year of that time"),
                ("normal_major_hurricanes", _NUM, "Major hurricanes in a mean year of that time"),
                ("energy_of_normal_pct", _NUM, "Energy, % of a mean year of that time. More than 100: a busy season"),
                ("first_day", _DAY, "First day with a storm in the record"),
                ("last_day", _DAY, "Last day with a storm in the record"),
                _EARLY,
            ],
            2,
            "Hurricane seasons: how many storms and hurricanes each ocean had in each year, their energy, and the "
            "normal. Before 1966 there were no satellites, so storms far out at sea are missing",
            rules.SEASON,
        ),
        (
            STATE,
            [
                ("state_code", _TEXT, "State such as FL. Joins to dim_state"),
                ("state", _TEXT, "Name"),
                ("hurricanes", _INT, "Hurricanes that came ashore there as a hurricane since 1851"),
                ("major_hurricanes", _INT, "Those of category 3 to 5 when they came ashore"),
                ("weaker_storms", _INT, "Storms that came ashore weaker than a hurricane"),
                ("hurricanes_30_years", _INT, "Hurricanes in the last 30 seasons"),
                ("last_hurricane_day", _DAY, "Day of the last hurricane"),
                ("last_hurricane", _TEXT, "Its name and season"),
                ("last_major_day", _DAY, "Day of the last major hurricane"),
                ("last_major_hurricane", _TEXT, "Its name and season"),
                ("strongest_storm", _TEXT, "Storm with the strongest wind when it came ashore"),
                ("strongest_wind_mph", _INT, "Its sustained wind then, miles an hour"),
            ],
            1,
            "How often hurricanes come ashore in each state of the USA since 1851, the last one and the strongest. A "
            "hurricane that comes ashore in one state and moves on over land counts only for the first",
            rules.STATE,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _stamped(rows: pa.Table, run: str) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", run), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_hurricanes", {"comment": f"Bronze: tracks of storms, as delivered. {CREDIT}"})
    comment = f"Each place of each storm, as delivered. {CREDIT}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": comment})
    loaded = ctx.sql(f"SELECT DISTINCT file, changed FROM {_t(RAW)}").to_pylist()  # noqa: S608
    known = {r["file"]: r["changed"] for r in loaded}
    settings = get_settings()
    rows: list[tuple[str | None, ...]] = []
    with client(transport) as http:
        files = source.newest(http, settings.hurricanes_url, settings.hurricanes_recent_url, wait_s)
        fresh = [f for f in files if known.get(f.name) != f.changed]
        for f in fresh:
            rows += source.read(http, f, wait_s)
    ctx.lineage([SOURCE], [RAW])
    gone = sorted(set(known) - {f.name for f in files})
    if not fresh and not gone:
        return StepOutcome(rows_in=0, rows_out=0, message="The newest tracks are here already")
    data = pa.table(dict(zip(source.COLUMNS, map(list, zip(*rows, strict=True)), strict=True))) if rows else None
    replaced = In("file", {*gone, *(f.name for f in fresh)})
    marks = {"olh.run_id": ctx.run_id}
    if data is None:
        tbl.delete(replaced, snapshot_properties=marks)
    else:
        tbl.overwrite(conform(_stamped(data, ctx.run_id), tbl), overwrite_filter=replaced, snapshot_properties=marks)
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"{len(rows):,} places from {len(fresh)} files")


def _read(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(RAW)}"))  # noqa: S608
    codes, basins, about = zip(*BASINS, strict=True)
    con.register("basins", pa.table({"basin_code": codes, "basin": basins, "about": about}))
    con.register("statuses", pa.table({"status": list(STATUS), "kind": list(STATUS.values())}))
    con.execute(f"CREATE TABLE typed AS {sql.TYPED_SQL}")
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_hurricanes", {"comment": f"Silver: tracks of storms, typed. {CREDIT}"})
    comment = f"Each storm and time. {CREDIT}"
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": comment})
    con = _read(ctx)
    ((nowhere, double, windless, other, gaps),) = con.sql(
        "SELECT count(*) FILTER (observed_at IS NULL OR latitude IS NULL OR longitude IS NULL "
        "OR abs(latitude) > 90 OR abs(longitude) > 180), "
        "count(*) - count(DISTINCT (storm_id, observed_at)), count(*) FILTER (wind_kt NOT BETWEEN 0 AND 200), "
        "coalesce(string_agg(DISTINCT status, ', ') FILTER (status NOT IN (SELECT status FROM statuses)), ''), "
        "(SELECT count(*) FROM range((SELECT min(season) FROM typed), (SELECT max(season) FROM typed)) r(y) "
        "WHERE y NOT IN (SELECT season FROM typed)) FROM typed"
    ).fetchall()
    checks = [
        ctx.quality(SILVER, "every place has a time and is on Earth", nowhere == 0, nowhere, 0),
        ctx.quality(SILVER, "a storm is at one place at a time", double == 0, double, 0),
        ctx.quality(SILVER, "no wind is impossible", windless == 0, windless, 0),
        ctx.quality(SILVER, "no season is missing", gaps == 0, gaps, 0),
    ]
    ctx.quality(SILVER, "the kinds of storm are the known ones", not other, other or 0, 0, warn_only=True)
    if not all(checks):
        raise DataQualityError(
            f"{nowhere} places have no time or are not on Earth, {double} are there twice, {windless} have an "
            f"impossible wind, and {gaps} seasons are missing"
        )
    rows = con.sql("SELECT * FROM typed ORDER BY storm_id, observed_at").to_arrow_table()
    tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [SILVER])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} places")


def _crossings(track: list[dict[str, Any]]) -> list[tuple[dict[str, Any], coasts.Place]]:
    """Where the track goes from the sea to land. A place counts again only after a day."""
    out: list[tuple[dict[str, Any], coasts.Place]] = []
    seen: dict[coasts.Place, dt.datetime] = {}
    on_land = coasts.ashore(track[0]["longitude"], track[0]["latitude"]) is not None
    for a, b in itertools.pairwise(track):
        if abs(b["longitude"] - a["longitude"]) > 180:  # over the date line, where there is no land
            on_land = False
            continue
        for i in range(1, PARTS + 1):
            there = {k: a[k] + (b[k] - a[k]) * i / PARTS for k in ("longitude", "latitude", "observed_at")}
            place = coasts.ashore(there["longitude"], there["latitude"])
            if place and not on_land and a["status"] in STORM:
                last = seen.get(place)
                if last is None or there["observed_at"] - last > dt.timedelta(days=1):
                    out.append((a | there, place))
                seen[place] = there["observed_at"]
            on_land = place is not None
    return out


def _landfalls(con: duckdb.DuckDBPyConnection) -> pa.Table:
    """Those that the source marks. Some are worked out: in the Atlantic for seasons without any mark (1976 to 1982,
    and the newest), in the Pacific for storms without one, because Iniki on Hawaii in 1992 has none either."""
    track = con.sql(
        "SELECT *, bool_or(record = 'L') OVER (PARTITION BY CASE basin_code WHEN 'AL' THEN season::VARCHAR "
        "ELSE storm_id END) IS TRUE AS is_marked FROM typed ORDER BY storm_id, observed_at"
    ).to_arrow_table()
    out = []
    for _, group in itertools.groupby(track.to_pylist(), key=lambda r: r["storm_id"]):
        points = list(group)
        if points[0]["is_marked"]:
            marked = [(p, coasts.nearest(p["longitude"], p["latitude"])) for p in points if p["record"] == "L"]
            found = [(p, place) for p, place in marked if place]  # a few marks are far out at sea
        else:
            found = _crossings(points)
        out += [
            {
                **{k: p[k] for k in ("storm_id", "observed_at", "status", "wind_kt", "pressure_hpa")},
                "latitude": round(p["latitude"], 2),
                "longitude": round(p["longitude"], 2),
                "place": place.name,
                "state_code": place.state_code,
                "country_code": place.country_code,
                "is_worked_out": not points[0]["is_marked"],
            }
            for p, place in found
        ]
    return pa.Table.from_pylist(
        out,
        schema=pa.schema(
            [
                *((n, pa.string()) for n in ("storm_id", "status", "place", "state_code", "country_code")),
                ("observed_at", pa.timestamp("us")),
                *((n, pa.int32()) for n in ("wind_kt", "pressure_hpa")),
                *((n, pa.float64()) for n in ("latitude", "longitude")),
                ("is_worked_out", pa.bool_()),
            ]
        ),
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_hurricanes", {"comment": f"Gold: hurricanes and storms. {CREDIT}"})
    con = _read(ctx)
    con.execute(sql.NAMED_SQL)
    con.register("landfalls", _landfalls(con))
    con.execute(f"CREATE TABLE fct_landfall AS {sql.LANDFALL_SQL}")
    con.execute(f"CREATE TABLE fct_storm AS {sql.STORM_SQL}")
    queries = {
        BASIN: "SELECT * FROM basins",
        STORMS: "SELECT * FROM fct_storm",
        TRACK: sql.TRACK_SQL,
        LANDFALL: "SELECT * FROM fct_landfall",
        SEASON: sql.SEASON_SQL,
        STATE: sql.STATE_SQL,
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], list(GOLD))
    con.register("seasons", ready[SEASON])
    ((year, storms, hurricanes, hit),) = con.sql(
        "SELECT season, named_storms, hurricanes, hurricanes_hit_usa FROM seasons WHERE basin_code = 'AL' "
        "ORDER BY season DESC LIMIT 1"
    ).fetchall()
    n = sum(data.num_rows for data in ready.values())
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(STORMS).current_snapshot().snapshot_id,
        message=f"Atlantic {year}: {storms} named storms, {hurricanes} hurricanes, {hit} hit the USA",
    )


pipeline = Pipeline(
    name="hurricanes_medallion",
    title="Hurricanes since 1851: Bronze → Silver → Gold",
    description="Loads the records of the National Hurricane Center: every hurricane and tropical storm of the "
    "Atlantic since 1851 and of the eastern and central Pacific since 1949, and those of this season. Builds one row "
    "for each storm with its strength and where it came ashore, tracks, landfalls by state and country, seasons "
    "against the normal, and how often each state is hit in Gold.",
    domain="hurricanes",
    example="Which hurricanes hit Florida as a major hurricane?",
    refresh=Refresh("50 14 * * *"),
    joins=(
        *(Join(t, BASIN, "basin_code") for t in (STORMS, TRACK, LANDFALL, SEASON)),
        *(Join(t, STORMS, "storm_id") for t in (TRACK, LANDFALL)),
        Join(LANDFALL, "gld_countries.dim_country", "country_code"),
        *(Join(t, "gld_us_banks.dim_state", "state_code") for t in (LANDFALL, STATE)),
    ),
    topics=(
        "hurricane",
        "hurricanes",
        "hurricane season",
        "tropical storm",
        "tropical storms",
        "tropical cyclone",
        "cyclones",
        "landfall",
        "landfalls",
        "major hurricane",
        "category 5",
        "saffir-simpson",
        "accumulated cyclone energy",
        "storm track",
        "katrina",
    ),
    steps=[
        Step("ingest", "Download the tracks that changed", ingest, [SOURCE], [RAW]),
        Step("refine", "Type and check them", refine, [RAW], [SILVER]),
        Step("gold", "Storms, landfalls, seasons and states", build_gold, [RAW], list(GOLD)),
    ],
)
