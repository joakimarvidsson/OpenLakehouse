"""Every confirmed planet around another star: the NASA Exoplanet Archive → Bronze → Gold (ADR-0262).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_space.exoplanets_raw``         one row for each planet, as the archive delivers it
* ``gld_space.fct_exoplanet``          each planet with its star, how it was found, its size and how far it is
* ``gld_space.fct_exoplanets_year``    the planets found in each year, by method
* ``gld_space.fct_exoplanet_finder``   the telescopes and observatories that found them
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import DataQualityError, Headline, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.pipelines.download import SourceError, client, get_text
from openlakehouse.quality import pa as pandera
from openlakehouse.quality import validate

from .pipeline import _INT, _META, _NUM, _TEXT, _YES, Column, _schema, _t

BRONZE = "brz_space.exoplanets_raw"
PLANET, YEAR, FINDER = "gld_space.fct_exoplanet", "gld_space.fct_exoplanets_year", "gld_space.fct_exoplanet_finder"
SOURCE = "https://exoplanetarchive.ipac.caltech.edu"
CREDIT = (
    "Source: NASA Exoplanet Archive, operated by the California Institute of Technology under contract with NASA "
    "(table of composite planet data), changed: units, size classes and counts worked out"
)
WHO = "the NASA Exoplanet Archive"
FIRST_YEAR = 1988  # the first planets are of 1992; with room for a signal that was seen before and confirmed later
LIGHT_YEARS = 3.26156  # in a parsec
# The light that a planet may get to have liquid water on a rocky surface, as a wide ("optimistic") habitable zone:
# from Mars long ago to Venus not long ago, Kopparapu et al. 2013. Earth gets 1.
TEMPERATE = (0.32, 1.78)
# name in the archive: (column here, type, what it is)
FIELDS: dict[str, Column] = {
    "pl_name": ("planet", _TEXT, "Name of the planet, such as Proxima Cen b: its star and a letter, b for the first"),
    "hostname": ("star", _TEXT, "Name of the star it goes around"),
    "sy_snum": ("stars_in_system", _INT, "Stars in the system. 2 and more: the star has companions"),
    "sy_pnum": ("planets_in_system", _INT, "Confirmed planets in the system"),
    "discoverymethod": ("method", _TEXT, "How it was found, such as Transit: the star dims as the planet passes"),
    "disc_year": ("discovery_year", _INT, "Year in which it was found"),
    "disc_facility": ("found_by", _TEXT, "Telescope or observatory that found it, such as Kepler"),
    "pl_orbper": ("year_days", _NUM, "Length of its year: days for one orbit around the star"),
    "pl_orbsmax": ("distance_from_star_au", _NUM, "Distance from its star. 1 is that of Earth from the Sun"),
    "pl_rade": ("radius_earths", _NUM, "Radius. 1 is Earth, 11.2 Jupiter. Worked out from the mass where not measured"),
    "pl_bmasse": ("mass_earths", _NUM, "Mass. 1 is Earth, 318 Jupiter. See mass_is for what kind of number it is"),
    "pl_bmassprov": (
        "mass_is",
        _TEXT,
        "measured, at least (the orbit's tilt is unknown), or estimated from the radius",
    ),
    "pl_orbeccen": ("eccentricity", _NUM, "Shape of the orbit: 0 is a circle, near 1 a long ellipse"),
    "pl_insol": ("light_vs_earth", _NUM, "Light that it gets from its star. 1 is what Earth gets from the Sun"),
    "pl_eqt": ("temperature_k", _NUM, "Temperature it would have without air, kelvin. Earth: 255"),
    "st_spectype": ("star_type", _TEXT, "Spectral type of the star, such as G2 V for the Sun. Often empty"),
    "st_teff": ("star_temperature_k", _NUM, "Temperature of the star's surface, kelvin. The Sun: 5772"),
    "st_rad": ("star_radius_suns", _NUM, "Radius of the star. 1 is the Sun"),
    "st_mass": ("star_mass_suns", _NUM, "Mass of the star. 1 is the Sun"),
    "sy_dist": ("distance_parsecs", _NUM, "Distance from us in parsecs, as astronomers measure it"),
    "ra": ("right_ascension_deg", _NUM, "Where it is in the sky: right ascension, degrees"),
    "dec": ("declination_deg", _NUM, "Where it is in the sky: declination, degrees. Below 0: southern sky"),
    "pl_controv_flag": ("is_disputed", _YES, "True when astronomers doubt in print that it is there"),
}
QUERY = f"select {','.join(FIELDS)} from pscomppars"
MASS_IS = {"Mass": "measured", "Msini": "at least", "Msin(i)/sin(i)": "measured", "M-R relationship": "estimated"}
MIN_PLANETS = 20  # fewer is no catalogue. The archive had 6,488 in January 2027

_RAW = [FIELDS[name] for name in FIELDS]
_BY_METHOD: list[Column] = [
    ("by_transit", _INT, "Of them found by transit: the star dims a little each time the planet passes in front"),
    ("by_radial_velocity", _INT, "Found by radial velocity: the star wobbles as the planet pulls on it"),
    ("by_other_methods", _INT, "Found in other ways, such as microlensing and pictures of the planet itself"),
]
GOLD = {
    PLANET: (
        _schema(
            [
                *_RAW[:12],
                *_RAW[12:15],
                (
                    "size_class",
                    _TEXT,
                    "By radius: Earth-size or smaller (below 1.25 Earths), Super-Earth (below 2), Neptune-like "
                    "(below 6), Jupiter-like (below 15), Larger than Jupiter",
                ),
                (
                    "is_temperate",
                    _YES,
                    f"True when it gets between {TEMPERATE[0]} and {TEMPERATE[1]} times the light of Earth, a wide "
                    "habitable zone. Says nothing about air, water or life. Empty when the light is unknown",
                ),
                *_RAW[15:19],
                ("distance_light_years", _NUM, "Distance from us in light years"),
                *_RAW[19:],
            ],
            key=1,
        ),
        "Every confirmed planet around another star (exoplanet), one row each, with its star, when and how it was "
        "found, its size, its year and how far it is from us. One set of numbers for each planet, put together by "
        "the archive from several studies. To count Earth-like candidates: is_temperate AND radius_earths < 1.6",
    ),
    YEAR: (
        _schema(
            [
                ("discovery_year", _INT, "Year. The newest one is not over"),
                ("planets", _INT, "Planets found in the year that are confirmed today"),
                ("planets_so_far", _INT, "All confirmed planets found up to the end of this year"),
                *_BY_METHOD,
                ("main_finder", _TEXT, "Telescope or observatory that found the most planets of the year"),
                ("earth_size", _INT, "Of the planets of the year: radius below 1.25 Earths"),
                ("temperate", _INT, "Of the planets of the year: in a wide habitable zone, see is_temperate"),
            ],
            key=1,
        ),
        "Planets around other stars (exoplanets) by the year in which they were found, with the methods. Planets "
        "that were withdrawn later are not counted. 2014 and 2016 are the large lists of the Kepler telescope",
    ),
    FINDER: (
        _schema(
            [
                ("found_by", _TEXT, "Telescope or observatory, such as Kepler"),
                ("planets", _INT, "Confirmed planets that it found"),
                ("share_pct", _NUM, "Part of all confirmed planets, %"),
                ("finder_rank", _INT, "1 found the most planets"),
                ("first_year", _INT, "Year of its first planet"),
                ("last_year", _INT, "Year of its newest planet"),
                ("main_method", _TEXT, "How most of its planets were found"),
                ("earth_size", _INT, "Of its planets: radius below 1.25 Earths"),
                ("temperate", _INT, "Of its planets: in a wide habitable zone, see is_temperate of the planets"),
            ],
            key=1,
        ),
        "The telescopes and observatories that found planets around other stars (exoplanets), with how many each "
        "found. Multiple Observatories stands for planets that several of them found together",
    ),
}
_SMALL, _MILD = "count(*) FILTER (radius_earths < 1.25)::INTEGER", "count(*) FILTER (is_temperate)::INTEGER"
PLANET_SQL = f"""
SELECT {", ".join(c for c, _, _ in _RAW[:15])},
       CASE WHEN radius_earths < 1.25 THEN 'Earth-size or smaller' WHEN radius_earths < 2 THEN 'Super-Earth'
            WHEN radius_earths < 6 THEN 'Neptune-like' WHEN radius_earths < 15 THEN 'Jupiter-like'
            WHEN radius_earths >= 15 THEN 'Larger than Jupiter' END AS size_class,
       light_vs_earth BETWEEN {TEMPERATE[0]} AND {TEMPERATE[1]} AS is_temperate,
       {", ".join(c for c, _, _ in _RAW[15:19])},
       round(distance_parsecs * {LIGHT_YEARS}, 2) AS distance_light_years,
       {", ".join(c for c, _, _ in _RAW[19:])}
FROM raw ORDER BY planet
"""  # noqa: S608 - the names are constants of this file
_METHODS = """count(*) FILTER (method = 'Transit')::INTEGER AS by_transit,
       count(*) FILTER (method = 'Radial Velocity')::INTEGER AS by_radial_velocity,
       count(*) FILTER (method NOT IN ('Transit', 'Radial Velocity'))::INTEGER AS by_other_methods"""
YEAR_SQL = f"""
WITH finders AS (SELECT discovery_year, found_by, count(*) AS n FROM planets GROUP BY ALL),
y AS (
    SELECT discovery_year, count(*)::INTEGER AS planets, {_METHODS}, {_SMALL} AS earth_size, {_MILD} AS temperate
    FROM planets GROUP BY 1
)
SELECT y.discovery_year, y.planets, sum(y.planets) OVER (ORDER BY y.discovery_year)::INTEGER AS planets_so_far,
       y.by_transit, y.by_radial_velocity, y.by_other_methods,
       (SELECT arg_max(f.found_by, (f.n, f.found_by)) FROM finders f WHERE f.discovery_year = y.discovery_year)
           AS main_finder,
       y.earth_size, y.temperate
FROM y ORDER BY 1
"""  # noqa: S608
FINDER_SQL = f"""
WITH methods AS (SELECT found_by, method, count(*) AS n FROM planets GROUP BY ALL)
SELECT p.found_by, count(*)::INTEGER AS planets, round(100.0 * count(*) / sum(count(*)) OVER (), 2) AS share_pct,
       row_number() OVER (ORDER BY count(*) DESC, p.found_by)::INTEGER AS finder_rank,
       min(p.discovery_year)::INTEGER AS first_year, max(p.discovery_year)::INTEGER AS last_year,
       (SELECT arg_max(m.method, (m.n, m.method)) FROM methods m WHERE m.found_by = p.found_by) AS main_method,
       {_SMALL} AS earth_size, {_MILD} AS temperate
FROM planets p GROUP BY p.found_by ORDER BY finder_rank
"""  # noqa: S608
_COUNT = pandera.Column("int32", pandera.Check.ge(0), nullable=False)
CONTRACTS = {
    PLANET: pandera.DataFrameSchema(
        {
            "star": pandera.Column(str, nullable=False),
            "method": pandera.Column(str, nullable=False),
            "radius_earths": pandera.Column(float, pandera.Check.in_range(0.05, 200), nullable=True),
            "distance_light_years": pandera.Column(float, pandera.Check.in_range(4, 100_000), nullable=True),
        },
        unique=["planet"],
    ),
    YEAR: pandera.DataFrameSchema({"planets": _COUNT, "planets_so_far": _COUNT}, unique=["discovery_year"]),
    FINDER: pandera.DataFrameSchema(
        {"planets": _COUNT, "share_pct": pandera.Column(float, pandera.Check.in_range(0, 100), nullable=False)},
        unique=["found_by"],
    ),
}


def _value(kind: Any, text: str) -> Any:
    if not text:
        return None
    if kind is _TEXT:
        return text
    return float(text) if kind is _NUM else int(text) if kind is _INT else text == "1"


def read(text: str) -> pa.Table:
    """The answer of the archive: a line for each planet, in the columns that were asked for."""
    lines = csv.reader(io.StringIO(text))
    try:
        if (header := next(lines, [])) != list(FIELDS):
            raise ValueError(f"columns {header[:6]}")
        kinds = [kind for _, kind, _ in _RAW]
        rows = [[_value(kind, v.strip()) for kind, v in zip(kinds, x, strict=True)] for x in lines if x]
        if not rows:
            raise ValueError("no planets")
    except (ValueError, IndexError) as e:
        raise SourceError(f"{WHO} answers in a form that this pipeline does not know: {e}") from e
    columns = dict(zip((name for name, _, _ in _RAW), zip(*rows, strict=True), strict=True))
    columns["mass_is"] = [MASS_IS.get(v, v) if v else None for v in columns["mass_is"]]
    kinds = {_TEXT: pa.string(), _INT: pa.int32(), _NUM: pa.float64(), _YES: pa.bool_()}
    return pa.table({name: pa.array(columns[name], kinds[kind]) for name, kind, _ in _RAW})


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0, today: dt.date | None = None) -> StepOutcome:
    """One question gets every planet. The archive changes and withdraws planets, so the answer replaces the one
    before."""
    ensure_namespace(ctx.catalog, "brz_space", {"comment": "Bronze: files as delivered"})
    tbl = ensure_table(
        ctx.catalog, BRONZE, _schema([*_RAW, *_META], key=1), properties={"comment": f"As delivered. {CREDIT}"}
    )
    with client(transport) as http:
        data = read(get_text(http, get_settings().exoplanets_url, {"query": QUERY, "format": "csv"}, WHO, wait_s))
    con = duckdb.connect()
    con.register("raw", data)
    this_year = (today or dt.datetime.now(dt.UTC).date()).year
    ((planets, names, unnamed, odd_years, new_kinds),) = con.sql(
        "SELECT count(*), count(DISTINCT planet), count(*) FILTER (planet IS NULL OR star IS NULL OR method IS NULL "
        f"OR found_by IS NULL), count(*) FILTER (discovery_year IS NULL OR discovery_year NOT BETWEEN {FIRST_YEAR} "
        f"AND {this_year}), count(*) FILTER (mass_is NOT IN ('measured', 'at least', 'estimated')) FROM raw"
    ).fetchall()
    if not ctx.quality(BRONZE, "it is a catalogue", planets >= MIN_PLANETS, planets, f">= {MIN_PLANETS}"):
        raise DataQualityError(f"{WHO} delivers {planets} planets")
    before = tbl.current_snapshot() and ctx.sql(f"SELECT count(*) AS n FROM {_t(BRONZE)}").to_pylist()[0]["n"]
    # planets are withdrawn now and then, a few at a time
    if before and not ctx.quality(
        BRONZE, "no planets are lost", planets >= 0.95 * before, planets, f">= 95% of {before}"
    ):
        raise DataQualityError(f"{WHO} delivers {planets} planets, and {before} are here")
    if not ctx.quality(BRONZE, "each planet is there once", names == planets, planets - names, 0):
        raise DataQualityError(f"{planets - names} planets are there twice")
    if not ctx.quality(BRONZE, "each planet has a name, a star and how it was found", not unnamed, unnamed, 0):
        raise DataQualityError(f"{unnamed} planets have no name, star, method or finder")
    if not ctx.quality(
        BRONZE, "each planet was found in a year that can be", not odd_years, odd_years, f"{FIRST_YEAR}-{this_year}"
    ):
        raise DataQualityError(f"{odd_years} planets were found before {FIRST_YEAR}, after {this_year} or in no year")
    ctx.quality(BRONZE, "the kinds of mass are known", not new_kinds, new_kinds, 0, warn_only=True)
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    data = data.append_column("_batch_id", pa.repeat(ctx.run_id, data.num_rows))
    data = data.append_column("_ingested_at", pa.repeat(now, data.num_rows))
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=planets, rows_out=planets, message=f"{planets:,} planets")


def build(ctx: StepContext) -> StepOutcome:
    ensure_namespace(
        ctx.catalog, "gld_space", {"comment": "Gold: launches, objects in orbit and planets of other stars"}
    )
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(BRONZE)}"))
    con.execute(f"CREATE TABLE planets AS {PLANET_SQL}")
    ready = {
        PLANET: con.sql("SELECT * FROM planets ORDER BY planet").to_arrow_table(),
        YEAR: con.sql(YEAR_SQL).to_arrow_table(),
        FINDER: con.sql(FINDER_SQL).to_arrow_table(),
    }
    for ident, data in ready.items():
        validate(ctx, ident, CONTRACTS[ident], data)
    for ident, data in ready.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], list(ready))
    last = ready[YEAR].slice(ready[YEAR].num_rows - 1).to_pylist()[0]
    n = sum(t.num_rows for t in ready.values())
    return StepOutcome(
        rows_in=ready[PLANET].num_rows,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(PLANET).current_snapshot().snapshot_id,
        message=f"{last['planets_so_far']:,} planets, {last['planets']:,} of them found in {last['discovery_year']}",
    )


pipeline = Pipeline(
    name="exoplanets_medallion",
    title="Planets around other stars: Bronze → Gold",
    description="Loads every confirmed planet around another star from the NASA Exoplanet Archive, with its star, "
    "when and how it was found, its size, its year and its distance from us. Builds the planets with a size class "
    "and whether they get about as much light as Earth, the discoveries by year and the telescopes that made them, "
    "in Gold.",
    domain="space",
    example="Which telescope found the most planets around other stars?",
    refresh=Refresh("25 5 * * 3"),
    headlines=(Headline("Confirmed planets around other stars", YEAR, "planets_so_far", "discovery_year", "planets"),),
    topics=(
        "exoplanet",
        "exoplanets",
        "planets around other stars",
        "planet around another star",
        "other stars",
        "habitable zone",
        "earth-like planet",
        "kepler telescope",
    ),
    steps=[
        Step("ingest", "Ask the archive for every planet and check the answer", ingest, [SOURCE], [BRONZE]),
        Step("build", "Planets with size class, years and finders", build, [BRONZE], list(GOLD)),
    ],
)
