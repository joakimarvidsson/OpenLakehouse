"""Rocket launches and what is in orbit: the catalogue GCAT → Bronze → Silver → Gold (ADR-0241).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_space.*_raw``               launches into orbit, sites, organizations, rockets and objects, as delivered
* ``slv_space.launch``              one row for each launch, typed
* ``slv_space.object``              one row for each satellite, rocket stage and piece of debris, typed
* ``gld_space.dim_site``            where rockets start: name, country, latitude and longitude
* ``gld_space.dim_rocket``          types of rocket: family, maker, size and what they carry
* ``gld_space.dim_operator``        who launches and who owns satellites
* ``gld_space.fct_launch``          every launch into orbit since Sputnik
* ``gld_space.fct_object``          every object ever catalogued, and if it is still there
* ``gld_space.fct_country``         one row for each country
* ``gld_space.fct_country_year``    launches by country and year
* ``gld_space.fct_orbit_year``      objects in orbit at the end of each year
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
from openlakehouse.pipelines.download import client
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
    TimestampType,
    TimestamptzType,
)

from . import places, rules, source
from . import transforms as sql

BRONZE = {f"brz_space.{table}": table for table in source.FILES}
SILVER_LAUNCH, SILVER_OBJECT = "slv_space.launch", "slv_space.object"
SITE, ROCKET, OPERATOR = "gld_space.dim_site", "gld_space.dim_rocket", "gld_space.dim_operator"
LAUNCH, OBJECT, COUNTRY = "gld_space.fct_launch", "gld_space.fct_object", "gld_space.fct_country"
COUNTRY_YEAR, ORBIT_YEAR = "gld_space.fct_country_year", "gld_space.fct_orbit_year"
SOURCE = "https://planet4589.org/space/gcat"
CREDIT = (
    "Data from GCAT (J. McDowell, planet4589.org/space/gcat), CC BY 4.0, changed: codes replaced by names, sites with "
    "several codes put together, and counts worked out"
)

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _YES, _DAY = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType(), DateType()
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


def _raw(columns: tuple[str, ...]) -> Schema:
    return _schema(
        [
            ("mark", _TEXT, "Date and size of the file. It is read again when they change"),
            *((c.lower(), _TEXT, f"{c}, as delivered") for c in columns),
            *_META,
        ]
    )


_LAUNCH_ID: Column = ("launch_id", _TEXT, "Launch, such as 1957 ALP (Sputnik 1), 2026-001, or 2026-F01 for a failure")
_COUNTRY_CODE: Column = ("country_code", _TEXT, "ISO code of three letters, such as USA. Empty for the Soviet Union")
_COUNTRY: Column = (
    "country",
    _TEXT,
    "Country of the operator, such as United States. The Soviet Union is until 1991 and Russia after that",
)
_KIND: Column = ("kind", _TEXT, f"{', '.join(sql.KINDS.values())}. A part is a cover or an adapter")

SILVER: dict[str, tuple[Schema, str]] = {
    SILVER_LAUNCH: (
        _schema(
            [
                _LAUNCH_ID,
                ("launch_date", _DAY, "Day (UTC)"),
                ("year", _INT, "Year"),
                ("launched_at", TimestampType(), "Day and time (UTC). Empty when the time is unsure"),
                ("rocket", _TEXT, "Type of rocket"),
                ("site_code_given", _TEXT, "Site, as the catalogue writes it"),
                ("launch_pad", _TEXT, "Pad"),
                ("operator_code", _TEXT, "Organization that launched it"),
                ("mission", _TEXT, "Name of the flight"),
                ("success_pct", _INT, "100 is a full success, 0 a failure"),
                ("result_code", _TEXT, "S success, F failure, U unknown"),
                ("is_deep_space", _YES, "To the Moon, the planets or the Sun"),
                ("payload_kg", _NUM, "Mass that reached orbit, kg"),
                ("orbit_code", _TEXT, "Orbit that was planned, such as LEO"),
                ("customer", _TEXT, "Who the payload was for"),
                ("is_megaconstellation", _YES, "For a network of hundreds of satellites"),
                *_META,
            ],
            key=1,
        ),
        "One row for each launch into orbit",
    ),
    SILVER_OBJECT: (
        _schema(
            [
                ("object_id", _TEXT, "Number in the catalogue GCAT"),
                ("norad_id", _INT, "Number at the US Space Force"),
                _LAUNCH_ID,
                ("name", _TEXT, "Name"),
                _KIND,
                ("owner_code", _TEXT, "Organization that owns it"),
                ("state_code", _TEXT, "Country, as the catalogue writes it"),
                ("launch_date", _DAY, "Day of the launch"),
                ("launch_year", _INT, "Year of the launch"),
                ("free_since", _DAY, "Day since when it flies on its own"),
                ("free_since_year", _INT, "Year since when it flies on its own"),
                ("ended_on", _DAY, "Day it came down or was destroyed"),
                ("ended_year", _INT, "Year it came down or was destroyed"),
                ("status", _TEXT, "What became of it, as delivered"),
                ("is_in_orbit", _YES, "In orbit around the Earth now"),
                ("is_active", _YES, "Thought to work"),
                ("was_in_orbit", _YES, "Was in orbit on its own, and is no more"),
                ("perigee_km", _NUM, "Lowest height, km"),
                ("apogee_km", _NUM, "Greatest height, km"),
                ("inclination_deg", _NUM, "Angle to the equator, degrees"),
                ("period_min", _NUM, "Minutes for one round"),
                ("orbit", _TEXT, "Kind of orbit"),
                *_META,
            ],
            key=1,
        ),
        "One row for each satellite, rocket stage, part and piece of debris",
    ),
}
# Table: columns, how many are the key, comment, contract, query
GOLD: dict[str, tuple[Schema, str, Any, str]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract, query)
    for ident, columns, key, comment, contract, query in (
        (
            SITE,
            [
                ("site_code", _TEXT, "Code in the catalogue"),
                ("launch_site", _TEXT, "Name, such as Cape Canaveral, Baikonur or Kourou"),
                ("full_name", _TEXT, "Name in full, often in the language of the country"),
                ("country", _TEXT, "Country where the place is today. Empty at sea"),
                ("country_code", _TEXT, "ISO code of three letters, such as KAZ"),
                ("latitude", _NUM, "Degrees north"),
                ("longitude", _NUM, "Degrees east"),
                ("launches", _LONG, "Launches into orbit from here, with failures"),
                ("first_launch", _DAY, "Day of the first launch into orbit"),
                ("last_launch", _DAY, "Day of the newest launch into orbit"),
            ],
            1,
            "Where rockets into orbit start: more than 40 launch sites with country, latitude and longitude",
            rules.SITE,
            sql.SITE_SQL,
        ),
        (
            ROCKET,
            [
                ("rocket", _TEXT, "Type of rocket, such as Falcon 9 or Long March 2D"),
                ("rocket_family", _TEXT, "Family, such as Soyuz, Long March 3 or Ariane 5/6"),
                ("maker", _TEXT, "Company or organization that builds it"),
                ("maker_country", _TEXT, "Country of the maker"),
                ("length_m", _NUM, "Length, m, of the largest version"),
                ("diameter_m", _NUM, "Diameter, m"),
                ("launch_mass_t", _NUM, "Mass at the start, tonnes"),
                ("low_orbit_kg", _NUM, "What it can carry to a low orbit, kg, about"),
                ("geostationary_kg", _NUM, "What it can carry on the way to a geostationary orbit, kg, about"),
                ("launches", _LONG, "Launches into orbit, with failures"),
                ("success_pct", _NUM, "Launches that succeeded, %"),
                ("first_launch", _DAY, "Day of the first launch into orbit"),
                ("last_launch", _DAY, "Day of the newest launch into orbit"),
            ],
            1,
            "Types of rocket that went into orbit: family, maker, size, what they carry, and how often they succeed",
            rules.ROCKET,
            sql.ROCKET_SQL,
        ),
        (
            OPERATOR,
            [
                ("operator_code", _TEXT, "Code in the catalogue"),
                ("operator", _TEXT, "Short name, such as SpaceX"),
                ("full_name", _TEXT, "Name in full"),
                ("kind", _TEXT, "company, civil government, military, or university or non-profit"),
                ("country", _TEXT, "Country, such as United States"),
                _COUNTRY_CODE,
            ],
            1,
            "Organizations that launch rockets or own satellites, with their country",
            rules.OPERATOR,
            sql.OPERATOR_SQL,
        ),
        (
            LAUNCH,
            [
                _LAUNCH_ID,
                ("launch_date", _DAY, "Day (UTC)"),
                ("year", _INT, "Year. The newest year is not over"),
                ("launched_at", TimestampType(), "Day and time (UTC). Empty when the time is unsure"),
                ("mission", _TEXT, "Name of the flight or of its payload, such as Starlink-424"),
                ("rocket", _TEXT, "Type of rocket, such as Falcon 9. Joins to dim_rocket"),
                ("rocket_family", _TEXT, "Family of the rocket, such as Soyuz"),
                ("site_code", _TEXT, "Joins to dim_site"),
                ("launch_site", _TEXT, "Name of the site, such as Cape Canaveral"),
                ("site_country", _TEXT, "Country where the site is today. Not the country that launched"),
                ("launch_pad", _TEXT, "Pad at the site"),
                ("operator_code", _TEXT, "Joins to dim_operator"),
                ("operator", _TEXT, "Who launched it, such as SpaceX"),
                _COUNTRY,
                _COUNTRY_CODE,
                ("result", _TEXT, "success, partial failure (a wrong orbit) or failure"),
                ("is_success", _YES, "The payload reached an orbit that it could use"),
                ("orbit", _TEXT, f"Orbit that was planned: {', '.join(dict.fromkeys(sql.ORBITS.values()))}"),
                ("is_deep_space", _YES, "To the Moon, the planets or the Sun"),
                ("customer", _TEXT, "Who the payload was for: government, commercial, or government and commercial"),
                ("is_megaconstellation", _YES, "For a network of hundreds of satellites, such as Starlink"),
                ("payload_kg", _NUM, "Mass that reached orbit, kg, about. Multiply tonnes by 1,000"),
                ("satellites", _LONG, "Satellites and spacecraft on board"),
            ],
            1,
            "Every launch of a rocket into orbit since Sputnik in 1957, with failures: when, from where, which rocket, "
            "who, what for, and if it worked. Without missiles and flights that only touch space",
            rules.LAUNCH,
            sql.LAUNCH_SQL,
        ),
        (
            OBJECT,
            [
                ("object_id", _TEXT, "Number in the catalogue GCAT"),
                ("norad_id", _INT, "Number at the US Space Force"),
                ("name", _TEXT, "Name, such as Starlink 1008"),
                ("series", _TEXT, "Name without its number, such as Starlink. Only for satellites"),
                _KIND,
                (
                    "launch_id",
                    _TEXT,
                    "Launch that brought it. Joins to fct_launch. Empty for a flight that was not one into orbit",
                ),
                ("launch_date", _DAY, "Day of the launch"),
                ("launch_year", _INT, "Year of the launch"),
                ("owner_code", _TEXT, "Joins to dim_operator"),
                ("owner", _TEXT, "Who owns it, such as SpaceX/Seattle"),
                ("country", _TEXT, "Country of the owner, such as United States"),
                _COUNTRY_CODE,
                ("is_in_orbit", _YES, "In orbit around the Earth now"),
                ("is_active", _YES, "A satellite that is thought to work"),
                ("status", _TEXT, "What became of it, such as Reentered Earth atmosphere"),
                ("ended_on", _DAY, "Day it came down or was destroyed. Empty when it is still there"),
                ("orbit", _TEXT, "Kind of orbit, such as low Earth, below 600 km. The newest that is known"),
                ("perigee_km", _NUM, "Lowest height above the Earth, km"),
                ("apogee_km", _NUM, "Greatest height above the Earth, km"),
                ("inclination_deg", _NUM, "Angle to the equator, degrees. 90 passes over the poles"),
                ("period_min", _NUM, "Minutes for one round about the Earth"),
            ],
            1,
            "Every satellite, rocket stage, part and piece of debris ever catalogued in space: owner, launch, orbit, "
            "and if it is still there and works. Filter on is_active for working satellites, on is_in_orbit for "
            "all that flies now",
            rules.OBJECT,
            sql.OBJECT_SQL,
        ),
        (
            COUNTRY,
            [
                ("country", _TEXT, "Country or organization of countries. The Soviet Union has its own row"),
                _COUNTRY_CODE,
                ("this_year", _INT, "The newest year in the catalogue, which is not over"),
                ("launches", _LONG, "Launches into orbit since 1957, with failures"),
                ("launches_this_year", _LONG, "Launches into orbit in this_year until now"),
                ("launches_last_year", _LONG, "Launches into orbit in the year before"),
                ("success_pct", _NUM, "Launches that succeeded, %"),
                ("first_launch", _DAY, "Day of the first launch into orbit"),
                ("satellites_ever", _LONG, "Satellites and spacecraft since 1957 whose launch succeeded"),
                ("active_satellites", _LONG, "Satellites that are thought to work now"),
                ("objects_in_orbit", _LONG, "All that flies now: satellites, stages, parts and debris"),
                ("debris_in_orbit", _LONG, "Rocket stages, parts and debris that fly now"),
                ("first_satellite", _DAY, "Day the first own satellite was launched"),
                ("rank_launches_this_year", _INT, "1 is the country with the most launches in this_year"),
                ("rank_active_satellites", _INT, "1 is the country with the most working satellites"),
            ],
            1,
            "Each country in space in one row: launches, working satellites and debris. To rank or compare countries, "
            "start here",
            rules.COUNTRY,
            sql.COUNTRY_SQL,
        ),
        (
            COUNTRY_YEAR,
            [
                _COUNTRY,
                ("year", _INT, "Year. The newest year is not over"),
                _COUNTRY_CODE,
                ("launches", _LONG, "Launches into orbit, with failures"),
                ("successes", _LONG, "Launches that succeeded"),
                ("failures", _LONG, "Launches that failed, or reached a wrong orbit"),
                ("payload_t", _NUM, "Mass that reached orbit, tonnes, about"),
                ("satellites", _LONG, "Satellites and spacecraft on board"),
                ("pct_of_world", _NUM, "% of all launches of the year"),
            ],
            2,
            "Launches into orbit by country and year since 1957. A year without a launch has no row",
            rules.COUNTRY_YEAR,
            sql.COUNTRY_YEAR_SQL,
        ),
        (
            ORBIT_YEAR,
            [
                ("year", _INT, "Year"),
                _KIND,
                ("added", _LONG, "Objects that came into orbit in the year. Debris counts from the breakup"),
                ("gone", _LONG, "Objects that came down in the year"),
                ("in_orbit", _LONG, "Objects in orbit at the end of the year. Add the kinds for all"),
            ],
            2,
            "How many satellites, rocket stages, parts and pieces of debris were in orbit around the Earth at the end "
            "of each year since 1957. Without the few pieces of which nobody knows the launch",
            rules.ORBIT_YEAR,
            sql.ORBIT_YEAR_SQL,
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
    ensure_namespace(ctx.catalog, "brz_space", {"comment": f"Bronze: launches and objects, as delivered. {CREDIT}"})
    base = get_settings().space_url.rstrip("/")
    n = files = 0
    with client(transport) as http:
        marks = source.changed(http, base, wait_s)
        todo = []
        for ident, table in BRONZE.items():
            path, columns = source.FILES[table]
            comment = f"{path}, as delivered. {CREDIT}"
            tbl = ensure_table(ctx.catalog, ident, _raw(columns), properties={"comment": comment})
            known = ctx.sql(f"SELECT DISTINCT mark FROM {_t(ident)}").to_pylist()  # noqa: S608
            if not marks[table] or [r["mark"] for r in known] != [marks[table]]:
                todo.append((table, tbl))
        # All files are read before the first table changes, so that they fit together.
        ready = [(table, tbl, source.rows(http, base, table, wait_s)) for table, tbl in todo]
    for table, tbl, rows in ready:
        marked = rows.append_column("mark", pa.repeat(marks[table], rows.num_rows))
        tbl.overwrite(conform(_stamped(marked, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        n, files = n + rows.num_rows, files + 1
    ctx.lineage([SOURCE], list(BRONZE))
    message = f"{files} files, {n:,} rows" if files else "Nothing changed since the last run"
    return StepOutcome(rows_in=n, rows_out=n, message=message)


def _read(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    """The rows of Bronze, the names of ``places``, and the launches and objects with types."""
    con = duckdb.connect()
    for ident, table in BRONZE.items():
        given = f"SELECT * EXCLUDE (mark, _batch_id, _ingested_at) FROM {_t(ident)}"  # noqa: S608
        con.register("rows", ctx.sql(given))
        con.execute(f"CREATE TABLE {table.removesuffix('_raw')} AS SELECT * FROM rows")
    con.execute("CREATE TABLE known_countries (code VARCHAR, country VARCHAR, country_code VARCHAR)")
    con.executemany("INSERT INTO known_countries VALUES (?, ?, ?)", [(k, *v) for k, v in places.COUNTRIES.items()])
    con.execute("CREATE TABLE same_site (code VARCHAR, stands_for VARCHAR)")
    con.executemany("INSERT INTO same_site VALUES (?, ?)", list(places.SAME_SITE.items()))
    con.execute("CREATE TABLE known_as (code VARCHAR, name VARCHAR, state VARCHAR)")
    con.executemany("INSERT INTO known_as VALUES (?, ?, ?)", [(k, *v) for k, v in places.KNOWN_AS.items()])
    con.execute(f"CREATE TABLE launch AS {sql.LAUNCH_SILVER}")
    con.execute(f"CREATE TABLE object AS {sql.OBJECT_SILVER}")
    con.execute(f"CREATE TABLE country_of AS {sql.COUNTRY_OF}")
    con.execute(f"CREATE TABLE site_codes AS {sql.SITE_CODES}")
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_space", {"comment": f"Silver: launches and objects, typed. {CREDIT}"})
    con = _read(ctx)

    def number(query: str) -> int:
        ((n,),) = con.sql(query).fetchall()
        return n or 0

    twice = number(
        "SELECT (SELECT count(*) - count(DISTINCT launch_id) FROM launch) "
        "+ (SELECT count(*) - count(DISTINCT object_id) FROM object)"
    )
    no_year = number("SELECT count(*) FROM launch WHERE year IS NULL")
    no_kind = number("SELECT count(*) FROM object WHERE kind IS NULL")
    no_site = number("SELECT count(*) FROM launch WHERE site_code_given NOT IN (SELECT given FROM site_codes)")
    no_launch = number(
        "SELECT count(*) FROM object WHERE kind = 'satellite or spacecraft' AND launch_id NOT IN "
        "(SELECT launch_id FROM launch) AND is_in_orbit"
    )
    unnamed = number(
        "SELECT count(DISTINCT state_code) FROM object WHERE state_code NOT IN (SELECT code FROM known_countries)"
    )
    checks = [
        ctx.quality(SILVER_LAUNCH, "every launch and object is there once", twice == 0, twice, 0),
        ctx.quality(SILVER_LAUNCH, "every launch has a year", no_year == 0, no_year, 0),
        ctx.quality(SILVER_OBJECT, "every object is of a kind that is known", no_kind == 0, no_kind, 0),
    ]
    ctx.quality(SILVER_LAUNCH, "nearly every site is known", no_site <= 5, no_site, 5, warn_only=True)
    ctx.quality(SILVER_OBJECT, "satellites in orbit have a launch", no_launch <= 100, no_launch, 100, warn_only=True)
    ctx.quality(SILVER_OBJECT, "every country has a name here", unnamed == 0, unnamed, 0, warn_only=True)
    if not all(checks):
        raise DataQualityError(
            f"{twice} launches or objects are there twice, {no_year} launches have no year, and {no_kind} objects are "
            "of an unknown kind"
        )
    n = 0
    for (ident, (schema, what)), given in zip(SILVER.items(), ("launch", "object"), strict=True):
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        rows = con.sql(f"SELECT * FROM {given} ORDER BY 1").to_arrow_table()  # noqa: S608
        tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        n += rows.num_rows
    ctx.lineage(list(BRONZE), list(SILVER))
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n:,} launches and objects")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_space", {"comment": f"Gold: rocket launches and objects in orbit. {CREDIT}"})
    con = _read(ctx)
    ready = {}
    for ident, (_, _, contract, query) in GOLD.items():
        name = ident.split(".")[1]
        # The launches take names from the dimensions, and the countries are counted from launches and objects.
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM ({query}) ORDER BY ALL")  # noqa: S608
        ready[ident] = con.sql(f"SELECT * FROM {name}").to_arrow_table()  # noqa: S608
        validate(ctx, ident, contract, ready[ident])
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(BRONZE), list(GOLD))
    ((year, launches, active),) = con.sql(
        "SELECT max(this_year), sum(launches_this_year)::BIGINT, sum(active_satellites)::BIGINT FROM fct_country"
    ).fetchall()
    n = sum(data.num_rows for data in ready.values())
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(LAUNCH).current_snapshot().snapshot_id,
        message=f"{launches:,} launches in {year} so far, and {active:,} satellites that work",
    )


pipeline = Pipeline(
    name="space_medallion",
    title="Rocket launches and satellites: Bronze → Silver → Gold",
    description="Loads GCAT, the catalogue of space objects by the astronomer J. McDowell: every launch of a rocket "
    "into orbit since Sputnik in 1957, and all satellites, rocket stages and pieces of debris, with those that are in "
    "orbit now. Builds a location dimension of launch sites, dimensions of rockets and operators, and tables of "
    "launches, objects, countries and years in Gold.",
    domain="space",
    example="How many rockets did SpaceX launch in 2025?",
    refresh=Refresh("30 8 * * 1"),
    joins=(
        Join(LAUNCH, SITE, "site_code"),
        Join(LAUNCH, ROCKET, "rocket"),
        Join(LAUNCH, OPERATOR, "operator_code"),
        Join(OBJECT, LAUNCH, "launch_id"),
        Join(COUNTRY, "gld_countries.dim_country", "country_code"),
        Join(SITE, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "space",
        "rocket",
        "satellite",
        "orbit",
        "spacex",
        "falcon 9",
        "starlink",
        "launch site",
        "spaceport",
        "space debris",
        "space junk",
        "soyuz",
        "long march",
        "sputnik",
        "baikonur",
        "cape canaveral",
    ),
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], list(BRONZE)),
        Step("refine", "Read dates, results and orbits, and check them", refine, list(BRONZE), list(SILVER)),
        Step("build_gold", "Name sites, rockets and countries, and count", build_gold, list(BRONZE), list(GOLD)),
    ],
)
