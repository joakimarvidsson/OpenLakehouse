"""Hazards medallion pipeline: storms and their damage in the USA, and earthquakes worldwide → Bronze → Silver → Gold
(ADR-0161).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_hazards.storms_raw``, ``earthquakes_raw``   as delivered, as text, with the file or year they came from
* ``slv_hazards.storms``, ``earthquakes``           one row for each, with numbers, times and the code of the place
* ``gld_hazards.dim_place``                         location dimension: counties, states, sea areas and countries
* ``gld_hazards.fct_storm_month``, ``fct_severe_storm``, ``fct_earthquake`` and ``fct_twelve_months``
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
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.expressions import EqualTo
from pyiceberg.schema import Schema
from pyiceberg.table import Table
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestampType,
    TimestamptzType,
)

from . import source
from .places import COUNTRIES, OCEAN, SEAS, STATE_OF, TERRITORIES, county_name, place_of
from .rules import MONTH_CONTRACT, PLACE_CONTRACT, QUAKE_CONTRACT, STORM_CONTRACT
from .transforms import (
    COUNTIES_SQL,
    KINDS,
    QUAKE_SQL,
    QUAKES_SQL,
    SEVERE_SQL,
    STORM_MONTH_SQL,
    STORMS_SQL,
    YEAR_SQL,
)

STORMS_RAW = "brz_hazards.storms_raw"
QUAKES_RAW = "brz_hazards.earthquakes_raw"
STORMS = "slv_hazards.storms"
QUAKES = "slv_hazards.earthquakes"
DIM = "gld_hazards.dim_place"
BY_MONTH = "gld_hazards.fct_storm_month"
SEVERE = "gld_hazards.fct_severe_storm"
QUAKE = "gld_hazards.fct_earthquake"
TWELVE = "gld_hazards.fct_twelve_months"
NOAA = "https://www.ncei.noaa.gov/stormevents/"
USGS = "https://earthquake.usgs.gov"
CREDIT = f"Sources: NOAA, Storm Events Database, {NOAA}; U.S. Geological Survey, {USGS}"
FIRST_YEAR = 1996  # NOAA has only tornadoes, wind and hail before
MOST_STATES = 45

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_BATCH: Column = ("batch_id", StringType(), "Pipeline run that loaded the year")
_STATE: Column = ("state_code", StringType(), "State of two letters, such as TX, or the number of a sea area")
_AS_ESTIMATED = "US dollars of that time, as local offices estimated it. Empty: no damage or no estimate"
_DEATHS: list[Column] = [
    ("deaths", LongType(), "People that the storm killed directly"),
    ("indirect_deaths", LongType(), "People who died because of it, such as in a crash on ice. Counted since 2006"),
    ("injuries", LongType(), "People that it hurt directly"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _raw(columns: tuple[str, ...]) -> Schema:
    return _schema(
        [
            ("source_year", IntegerType(), "Year that was asked for"),
            ("source_file", StringType(), "File or question that it came from"),
            *((c.lower(), StringType(), "As delivered") for c in columns),
            *_META,
        ]
    )


BRONZE: dict[str, tuple[Schema, str]] = {
    STORMS_RAW: (_raw(source.STORM_COLUMNS), "Storms in the USA as delivered, without the stories"),
    QUAKES_RAW: (_raw(source.QUAKE_COLUMNS), "Earthquakes of magnitude 4.5 and more as delivered"),
}
SILVER: dict[str, tuple[Schema, str]] = {
    STORMS: (
        _schema(
            [
                ("storm_id", LongType(), "Number of NOAA"),
                ("episode_id", LongType(), "Storms of the same weather have the same one"),
                ("year", IntegerType(), "Year of the file"),
                _STATE,
                ("place_code", StringType(), "County (five digits) where known, else the state or sea area"),
                ("area", StringType(), "County or forecast zone, as NOAA writes it"),
                ("kind", StringType(), "Tornado, Hurricane, Flood, Hail, Wind, Winter storm, Heat and so on"),
                ("event_type", StringType(), "The finer name of the National Weather Service"),
                ("began_at", TimestampType(), "Local time, see timezone"),
                ("ended_at", TimestampType(), "Local time"),
                ("timezone", StringType(), "As delivered, such as CST-6"),
                *_DEATHS,
                ("property_damage_usd", DoubleType(), _AS_ESTIMATED),
                ("crop_damage_usd", DoubleType(), _AS_ESTIMATED),
                ("hail_inches", DoubleType(), "Largest hailstone"),
                ("wind_mph", DoubleType(), "Strongest wind, miles an hour"),
                ("tornado_scale", IntegerType(), "0 to 5 on the Fujita scale, enhanced since 2007"),
                ("latitude", DoubleType(), "Where it began"),
                ("longitude", DoubleType(), "Where it began"),
                _BATCH,
            ],
            key=1,
        ),
        "Storms in the USA since 1996, one row for each storm and county or zone",
    ),
    QUAKES: (
        _schema(
            [
                ("earthquake_id", StringType(), "Id of the USGS"),
                ("year", IntegerType(), "Year (UTC)"),
                ("happened_at", TimestamptzType(), "UTC"),
                ("magnitude", DoubleType(), "Mostly moment magnitude for strong ones"),
                ("magnitude_type", StringType(), "How it was measured, such as mww or mb"),
                ("depth_km", DoubleType(), "Below the ground"),
                ("latitude", DoubleType(), "Of the epicentre"),
                ("longitude", DoubleType(), "Of the epicentre"),
                ("place", StringType(), "Such as 190 km SSE of Baubau, Indonesia"),
                ("place_code", StringType(), "US state, nearest country or OCEAN"),
                ("is_reviewed", BooleanType(), "False: a computer found it and nobody has checked it yet"),
                _BATCH,
            ],
            key=1,
        ),
        "Earthquakes of magnitude 4.5 and more, without explosions and landslides",
    ),
}
GOLD: dict[str, tuple[Schema, str]] = {
    DIM: (
        _schema(
            [
                (
                    "place_code",
                    StringType(),
                    "County: five digits (FIPS), such as 48201. State: TX. Country: ISO code, such as JPN. OCEAN: far "
                    "from land",
                ),
                ("place", StringType(), "Name, such as Harris, Texas, Texas or Japan"),
                ("kind", StringType(), "county, state, territory, sea area, country or ocean"),
                ("state_code", StringType(), "US state or territory of two letters. Empty for others"),
                ("state", StringType(), "Name of the state"),
                ("region", StringType(), "Northeast, Midwest, South or West. Empty outside the states"),
                ("country_code", StringType(), "ISO code of three letters. Empty for sea areas"),
                ("latitude", DoubleType(), "Counties: the middle of the storms that began there"),
                ("longitude", DoubleType(), "The same"),
            ],
            key=1,
        ),
        "Where storms and earthquakes happen: US counties, states and sea areas, countries and the ocean",
    ),
    BY_MONTH: (
        _schema(
            [
                ("place_code", StringType(), "County where known, else the state or sea area. Joins to dim_place"),
                ("month_end", DateType(), "Last day of the month in which the storms began"),
                ("kind", StringType(), f"Kind of storm: {', '.join(KINDS)} or Other"),
                ("state_code", StringType(), "State of two letters, such as TX. For figures of a state, group by this"),
                ("storms", LongType(), "Reports. A storm that crosses three counties counts three times"),
                *_DEATHS,
                ("property_damage_usd", DoubleType(), _AS_ESTIMATED),
                ("crop_damage_usd", DoubleType(), _AS_ESTIMATED),
                (
                    "damage_usd",
                    DoubleType(),
                    "Property and crops together, US dollars of that time",
                ),
                ("strongest_tornado", IntegerType(), "0 to 5 on the Fujita scale"),
                ("largest_hail_inches", DoubleType(), "Largest hailstone"),
                ("strongest_wind_mph", DoubleType(), "Strongest wind, miles an hour"),
            ],
            key=3,
        ),
        "Storms in the USA by county, month and kind since 1996: how many, deaths, injuries and damage. NOAA publishes "
        "them about three months later. Damage is an estimate and missing for some disasters, such as the fires in Los "
        "Angeles in 2025. Join dim_place on place_code",
    ),
    SEVERE: (
        _schema(
            [
                ("storm_id", LongType(), "Number of NOAA"),
                ("episode_id", LongType(), "Storms of the same weather have the same one"),
                ("day", DateType(), "Day on which it began"),
                _STATE,
                ("place_code", StringType(), "County where known, else the state or sea area. Joins to dim_place"),
                ("area", StringType(), "County or forecast zone, as NOAA writes it"),
                ("kind", StringType(), "Tornado, Hurricane, Flood and so on"),
                ("event_type", StringType(), "The finer name of the National Weather Service"),
                *_DEATHS,
                ("property_damage_usd", DoubleType(), _AS_ESTIMATED),
                ("crop_damage_usd", DoubleType(), _AS_ESTIMATED),
                (
                    "damage_usd",
                    DoubleType(),
                    "Property and crops together, US dollars of that time",
                ),
                ("tornado_scale", IntegerType(), "0 to 5 on the Fujita scale"),
                ("latitude", DoubleType(), "Where it began"),
                ("longitude", DoubleType(), "Where it began"),
            ],
            key=1,
        ),
        "Single storms in the USA that killed somebody or cost at least 1 million dollars. For all storms use "
        "fct_storm_month. A hurricane has one row for each county or zone and effect: add up episode_id. Join "
        "dim_place on place_code",
    ),
    QUAKE: (
        _schema(
            [
                ("earthquake_id", StringType(), "Id of the USGS"),
                ("happened_at", TimestamptzType(), "UTC"),
                ("day", DateType(), "Day (UTC)"),
                ("place_code", StringType(), "US state, nearest country or OCEAN. Joins to dim_place"),
                ("magnitude", DoubleType(), "6 is strong, 7 is major, 8 is great. One more is 32 times the energy"),
                ("depth_km", DoubleType(), "Below the ground. Shallow ones do more damage"),
                ("latitude", DoubleType(), "Of the epicentre"),
                ("longitude", DoubleType(), "Of the epicentre"),
                ("place", StringType(), "Such as 190 km SSE of Baubau, Indonesia"),
                ("is_reviewed", BooleanType(), "False: a computer found it and nobody has checked it yet"),
            ],
            key=1,
        ),
        "Earthquakes of magnitude 4.5 and more worldwide since 1996, one row for each. Join dim_place on place_code",
    ),
    TWELVE: (
        _schema(
            [
                ("month_end", DateType(), "Last day of the twelve months"),
                ("storm_deaths_12m", LongType(), "People that storms killed directly in the USA in twelve months"),
                ("storm_damage_12m_usd", DoubleType(), "Damage by storms in the USA in twelve months, US dollars"),
                ("tornadoes_12m", LongType(), "Reports of tornadoes in the USA in twelve months"),
                ("strong_earthquakes_12m", LongType(), "Earthquakes of magnitude 6 or more worldwide in twelve months"),
            ],
            key=1,
        ),
        "Twelve months up to each month: deaths and damage by storms in the USA, tornadoes, and strong earthquakes "
        "worldwide. Never add up its rows. Storms end about three months before the newest month",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def check(p: dict[str, Any]) -> None:
    last = dt.datetime.now(dt.UTC).year - 1
    if not FIRST_YEAR <= int(p["start_year"]) <= last:
        raise ValueError(f"start_year must be from {FIRST_YEAR} to {last}")


def _tables(ctx: StepContext, namespace: str, layer: dict[str, tuple[Schema, str]], comment: str) -> dict[str, Table]:
    ensure_namespace(ctx.catalog, namespace, {"comment": f"{comment}. {CREDIT}"})
    return {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{about}. {CREDIT}"})
        for ident, (schema, about) in layer.items()
    }


def _replace(ctx: StepContext, tbl: Table, data: pa.Table, column: str, year: int, there: bool) -> None:
    properties = {"olh.run_id": ctx.run_id}
    if there:
        tbl.overwrite(conform(data, tbl), overwrite_filter=EqualTo(column, year), snapshot_properties=properties)
    else:
        tbl.append(conform(data, tbl), snapshot_properties=properties)


def _loaded(ctx: StepContext, ident: str) -> dict[int, str]:
    found = ctx.sql(f"SELECT source_year, max(source_file) AS f FROM {_t(ident)} GROUP BY 1")  # noqa: S608
    return {r["source_year"]: r["f"] for r in found.to_pylist()}


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    """A year of storms is fetched again when NOAA has a newer file of it. Earthquakes are corrected for months, so this
    year and the one before are always asked for again."""
    tables = _tables(ctx, "brz_hazards", BRONZE, "Bronze: storms and earthquakes as delivered")
    settings, first, today = get_settings(), int(ctx.params["start_year"]), dt.datetime.now(dt.UTC)
    total = 0

    def keep(ident: str, year: int, file: str, found: dict[str, list[str | None]], there: bool) -> int:
        n = len(next(iter(found.values())))
        data = pa.table(
            {
                "source_year": pa.array([year] * n, pa.int32()),
                "source_file": pa.array([file] * n, pa.string()),
                **{c.lower(): pa.array(v, pa.string()) for c, v in found.items()},
                "_batch_id": pa.array([ctx.run_id] * n, pa.string()),
                "_ingested_at": pa.array([today] * n, pa.timestamp("us", tz="UTC")),
            }
        )
        _replace(ctx, tables[ident], data, "source_year", year, there)
        return n

    with source.client() as http:
        files = {y: f for y, f in source.storm_files(http, settings.storms_url).items() if y >= first}
        if not files:
            raise DataQualityError(f"NOAA has no storms since {first}")
        gaps = sorted(set(range(min(files), max(files))) - files.keys())
        if not ctx.quality(STORMS_RAW, "every year has a file", not gaps, ", ".join(map(str, gaps)) or "all", "all"):
            raise DataQualityError(f"NOAA has no file of storms for {', '.join(map(str, gaps))}")
        ctx.quality(STORMS_RAW, "the newest year is there", max(files) >= today.year - 1, max(files), warn_only=True)
        have = _loaded(ctx, STORMS_RAW)
        for year, file in sorted(files.items()):
            if have.get(year) == file:
                continue
            found = source.storms(http, settings.storms_url, file)
            states = len(set(found["STATE_FIPS"]) & {n for n, code in STATE_OF.items() if code in STATES})
            if not ctx.quality(STORMS_RAW, f"{year}: most states", states >= MOST_STATES, states, f">= {MOST_STATES}"):
                raise DataQualityError(f"the storms of {year} are from {states} states only")
            n = keep(STORMS_RAW, year, file, found, year in have)
            total += n
            ctx.log(f"{year}: {n} storms from {file}")
        have = _loaded(ctx, QUAKES_RAW)
        for year in range(first, today.year + 1):
            if year in have and year < today.year - 1:
                continue
            found = source.earthquakes(http, settings.earthquakes_url, year)
            n = len(found["id"])
            ctx.quality(QUAKES_RAW, f"{year}: earthquakes", n > 0 or year >= today.year, n, "> 0", warn_only=True)
            if n:
                total += keep(QUAKES_RAW, year, f"earthquakes {year}", found, year in have)
                ctx.log(f"{year}: {n} earthquakes")
    ctx.lineage([NOAA, USGS], list(BRONZE))
    return StepOutcome(rows_in=total, rows_out=total, message=f"{total} new or corrected reports")


def refine(ctx: StepContext) -> StepOutcome:
    """Year by year, and only the years that this or an unfinished run has loaded."""
    tables = _tables(ctx, "slv_hazards", SILVER, "Silver: one row for each storm and earthquake")
    con = duckdb.connect()
    con.register("states", pa.table({"number": [*STATE_OF, *SEAS], "place_code": [*STATE_OF.values(), *SEAS]}))
    kinds = [(e, k) for k, events in KINDS.items() for e in events]
    con.register("kinds", pa.table({"event_type": [e for e, _ in kinds], "kind": [k for _, k in kinds]}))
    rows_in = rows_out = 0
    for raw, ident, query, contract in (
        (STORMS_RAW, STORMS, STORMS_SQL, STORM_CONTRACT),
        (QUAKES_RAW, QUAKES, QUAKES_SQL, QUAKE_CONTRACT),
    ):
        done = {
            r["year"]: r["batch"]
            for r in ctx.sql(f"SELECT year, max(batch_id) AS batch FROM {_t(ident)} GROUP BY 1").to_pylist()  # noqa: S608
        }
        batches = ctx.sql(f"SELECT source_year AS year, max(_batch_id) AS batch FROM {_t(raw)} GROUP BY 1")  # noqa: S608
        for r in sorted(batches.to_pylist(), key=lambda r: r["year"]):
            year, batch = r["year"], r["batch"]
            if done.get(year) == batch:
                continue
            delivered = ctx.sql(f"SELECT * FROM {_t(raw)} WHERE source_year = {year}")  # noqa: S608
            con.register("raw", delivered)
            places = sorted({p for p in delivered["place"].to_pylist() if p}) if ident == QUAKES else []
            con.register("found", pa.table({"place": places, "place_code": [place_of(p) for p in places]}))
            data = con.sql(query, params={"year": year}).to_arrow_table()
            validate(ctx, ident, contract, data)
            data = data.append_column("batch_id", pa.array([batch] * data.num_rows, pa.string()))
            _replace(ctx, tables[ident], data, "year", year, year in done)
            rows_in += delivered.num_rows
            rows_out += data.num_rows
    ctx.lineage(list(BRONZE), list(SILVER))
    return StepOutcome(rows_in=rows_in, rows_out=rows_out, message=f"{rows_out} storms and earthquakes")


def _places(counties: list[dict[str, Any]]) -> pa.Table:
    rows: list[dict[str, Any]] = [
        {
            "place_code": c["place_code"],
            "place": f"{county_name(c['area'])}, {STATES[c['state_code']][0]}",
            "kind": "county",
            "state_code": c["state_code"],
            "state": STATES[c["state_code"]][0],
            "region": STATES[c["state_code"]][1],
            "country_code": "USA",
            "latitude": c["latitude"],
            "longitude": c["longitude"],
        }
        for c in counties
    ]
    for code, (name, region, _) in STATES.items():
        rows.append({"place_code": code, "place": name, "kind": "state", "state_code": code, "state": name})
        rows[-1] |= {"region": region, "country_code": "USA"}
    for code, (name, iso) in TERRITORIES.items():
        rows.append({"place_code": code, "place": name, "kind": "territory", "state_code": code, "state": name})
        rows[-1] |= {"country_code": iso}
    rows += [{"place_code": c, "place": n, "kind": "sea area"} for c, n in SEAS.items()]
    names = {code: name for name, code in COUNTRIES.items() if len(name) > 2}  # the last name wins
    rows += [{"place_code": c, "place": n, "kind": "country", "country_code": c} for c, n in names.items()]
    rows.append({"place_code": OCEAN, "place": "Ocean, far from land", "kind": "ocean"})
    return pa.Table.from_pylist(
        sorted(rows, key=lambda r: r["place_code"]),
        schema=pa.schema([(f.name, pa.float64() if "itude" in f.name else pa.string()) for f in GOLD[DIM][0].fields]),
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    names = {"storms": _t(STORMS), "quakes": _t(QUAKES)}
    built = {
        DIM: _places(ctx.sql(COUNTIES_SQL.format(**names)).to_pylist()),
        BY_MONTH: ctx.sql(STORM_MONTH_SQL.format(**names)),
        SEVERE: ctx.sql(SEVERE_SQL.format(**names)),
        QUAKE: ctx.sql(QUAKE_SQL.format(**names)),
    }
    con = duckdb.connect()
    con.register("storm_month", built[BY_MONTH])
    con.register("quake", built[QUAKE])
    con.register("place", built[DIM])
    ((first, until),) = con.execute("SELECT min(month_end), max(month_end) FROM storm_month").fetchall()
    today = dt.datetime.now(dt.UTC).date()
    last = max(until, today.replace(day=1) - dt.timedelta(days=1))  # the last whole month
    built[TWELVE] = con.sql(YEAR_SQL, params={"first": first, "last": last, "storms_until": until}).to_arrow_table()
    validate(ctx, DIM, PLACE_CONTRACT, built[DIM])
    validate(ctx, BY_MONTH, MONTH_CONTRACT, built[BY_MONTH])
    ((lost,),) = con.execute(
        "SELECT string_agg(DISTINCT place_code, ', ') FROM (SELECT place_code FROM storm_month UNION ALL "
        "SELECT place_code FROM quake) WHERE place_code NOT IN (SELECT place_code FROM place)"
    ).fetchall()
    if not ctx.quality(DIM, "every place_code is in dim_place", not lost, lost or "all", "all"):
        raise DataQualityError(f"no place for {lost}")
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first.
    tables = _tables(ctx, "gld_hazards", GOLD, "Gold: storms in the USA and earthquakes worldwide")
    for ident in GOLD:
        tables[ident].overwrite(conform(built[ident], tables[ident]), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER), list(GOLD))
    ((storms,),) = con.execute("SELECT sum(storms)::BIGINT FROM storm_month").fetchall()
    return StepOutcome(
        rows_in=storms + built[QUAKE].num_rows,
        rows_out=sum(t.num_rows for name, t in built.items() if ".fct_" in name),
        snapshot_id=ctx.catalog.load_table(BY_MONTH).current_snapshot().snapshot_id,
        message=f"{storms} storms up to {until}, {built[QUAKE].num_rows} earthquakes",
    )


pipeline = Pipeline(
    name="hazards_medallion",
    title="Storms, their damage and earthquakes: Bronze → Silver → Gold",
    description="Loads 1.8 million reports of tornadoes, hurricanes, floods, hail, heat and other storms in the USA "
    "since 1996 from NOAA, with deaths and damage by county, and the earthquakes of magnitude 4.5 and more worldwide "
    "from the US Geological Survey. Builds a location dimension of counties, states, sea areas and countries.",
    domain="hazards",
    example="Which counties had the most damage by hail in the last ten years?",
    refresh=Refresh("50 9 * * *"),
    headlines=(
        Headline("Deaths by storms in the USA in twelve months", TWELVE, "storm_deaths_12m", "month_end", "deaths"),
        Headline("Damage by storms in the USA in twelve months", TWELVE, "storm_damage_12m_usd", "month_end", "USD"),
        Headline("Tornadoes in the USA in twelve months", TWELVE, "tornadoes_12m", "month_end", "tornadoes"),
        Headline(
            "Strong earthquakes worldwide in twelve months",
            TWELVE,
            "strong_earthquakes_12m",
            "month_end",
            "earthquakes",
        ),
    ),
    joins=(
        Join(BY_MONTH, DIM, "place_code"),
        Join(SEVERE, DIM, "place_code"),
        Join(QUAKE, DIM, "place_code"),
        Join(DIM, "gld_countries.dim_country", "country_code"),
        Join(DIM, "gld_us_banks.dim_state", "state_code"),
        Join(DIM, "gld_us_counties.dim_county", "place_code", "county_code"),
    ),
    topics=(
        "storm",
        "storms",
        "tornado",
        "tornadoes",
        "hurricane",
        "hurricanes",
        "flood",
        "floods",
        "hail",
        "wildfire",
        "wildfires",
        "blizzard",
        "heat wave",
        "drought damage",
        "natural disaster",
        "natural disasters",
        "earthquake",
        "earthquakes",
    ),
    params=[Param("start_year", "integer", FIRST_YEAR, "First year to load, from 1996")],
    steps=[
        Step("ingest", "Fetch new and corrected years", ingest, [NOAA, USGS], list(BRONZE)),
        Step("refine", "Numbers, times and places of each", refine, list(BRONZE), list(SILVER)),
        Step("build_gold", "Build places, months, severe storms and earthquakes", build_gold, list(SILVER), list(GOLD)),
    ],
    validate=check,
)
