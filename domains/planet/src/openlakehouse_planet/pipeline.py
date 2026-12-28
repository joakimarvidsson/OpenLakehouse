"""How the planet changes: temperatures, gases in the air, sea ice and sea level → Bronze → Silver → Gold (ADR-0238).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_planet.lines_raw``               each line with figures of the files, as delivered
* ``slv_planet.reading_month``           typed, one row for each measure, zone and month
* ``gld_planet.dim_zone``                the planet, its halves, belts of latitude and a station, with latitudes
* ``gld_planet.fct_year``                all measures of the whole planet, one row for each year since 1850
* ``gld_planet.fct_temperature_month``   how much warmer each zone was than in 1850 to 1900, by month
* ``gld_planet.fct_temperature_year``    the same by year, with the mean of ten years and the rank
* ``gld_planet.fct_gas_month``           CO2, methane and nitrous oxide in the air
* ``gld_planet.fct_sea_ice_month``       sea ice of the Arctic and the Antarctic
* ``gld_planet.fct_sea_level_month``     the level of the oceans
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
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

RAW, READINGS = "brz_planet.lines_raw", "slv_planet.reading_month"
ZONE, YEAR = "gld_planet.dim_zone", "gld_planet.fct_year"
SOURCES = [
    "https://www.ncei.noaa.gov/products/land-based-station/noaa-global-temp",
    "https://gml.noaa.gov/ccgg/trends",
    "https://nsidc.org/data/g02135",
    "https://www.star.nesdis.noaa.gov/socd/lsa/SeaLevelRise",
]
_NOAA_T = "Source: NOAAGlobalTemp, NOAA National Centers for Environmental Information"
_NOAA_G = (
    "Source: Trends in atmospheric gases, NOAA Global Monitoring Laboratory; CO2 of 1958 to 1974 by the Scripps "
    "Institution of Oceanography"
)
_NSIDC = (
    "Source: Fetterer, F., Knowles, K., Meier, W. N., Savoie, M., Windnagel, A. K. & Stafford, T., Sea Ice Index, "
    "Version 4, National Snow and Ice Data Center, doi:10.7265/a98x-0f50"
)
_LSA = "Altimetry data are provided by NOAA Laboratory for Satellite Altimetry"
CREDIT = "Sources: NOAA (temperatures, gases, sea level) and the National Snow and Ice Data Center (sea ice)"
KEPT = 0.98  # a new load has at least this share of the readings of the last one
MAY_LACK = 4  # months in a series: around New Year of 1988 no satellite measured the ice

Column = tuple[str, Any, str]
_TEXT, _INT, _NUM, _YES, _DAY = StringType(), IntegerType(), DoubleType(), BooleanType(), DateType()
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
        ("series", _TEXT, "temperature, gas, ice or sea_level"),
        ("part", _TEXT, "land_ocean, land or ocean, the gas, or the sea"),
        ("zone", _TEXT, "Part of the planet"),
        ("file", _TEXT, "File it came from"),
        ("line", _INT, "Line in the file"),
        ("text", _TEXT, "The line as delivered"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        (
            "measure",
            _TEXT,
            "temperature (°C against 1991 to 2020), CO2 (ppm), CH4 or N2O (ppb), ice_extent or ice_area (million km²) "
            "or sea_level (mm against the mean of the source)",
        ),
        ("zone_code", _TEXT, "Part of the planet"),
        ("part", _TEXT, "land_ocean, land or ocean for temperatures, else air, sea or ocean"),
        ("month", _DAY, "First day of the month"),
        ("value", _NUM, "Reading"),
        ("trend", _NUM, "For gases: the reading without the seasons, as worked out by the source"),
        *_META,
    ],
    key=4,
)
_ZONE: Column = ("zone_code", _TEXT, "Part of the planet, such as globe or 60N_90N. Joins to dim_zone")
_ZONE_NAME: Column = ("zone", _TEXT, "Name of the part of the planet, such as Whole planet or Arctic (60°N to 90°N)")
_SURFACE: Column = (
    "surface",
    _TEXT,
    "land_ocean (all), land or ocean. Filter on one, land_ocean if nothing else is asked. Only the whole planet has "
    "land and ocean alone",
)
_MONTH: Column = ("month", _DAY, "First day of the month")
_YEAR: Column = ("year", _INT, "Year")
_WARMER = "How many °C warmer than the mean of 1850 to 1900, before most of the warming. Below zero: colder"
_RECENT = "How many °C warmer than the mean of 1991 to 2020, the normal of today"
_WHOLE: Column = ("is_whole", _YES, "All twelve months are there. Filter on this to compare years")
_MONTHS: Column = ("months", _INT, "Months that are there. Less than 12: the year is not over")
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), comment, contract)
    for ident, columns, key, comment, contract in (
        (
            ZONE,
            [
                ("zone_code", _TEXT, "Key, such as globe, northern_half or 60N_90N"),
                ("zone", _TEXT, "Name"),
                ("kind", _TEXT, "planet, half, belt or station. The six belts together are the planet"),
                ("latitude_from", _NUM, "Southern edge in degrees. Below zero: south of the equator"),
                ("latitude_to", _NUM, "Northern edge in degrees"),
            ],
            1,
            "Parts of the planet by latitude: the globe, its halves, six belts and the station on Mauna Loa",
            rules.ZONE,
        ),
        (
            YEAR,
            [
                _YEAR,
                _WHOLE,
                _MONTHS,
                ("warmer_than_1850_1900_c", _NUM, f"Whole planet, land and ocean. {_WARMER}"),
                ("warmest_rank", _INT, "1 is the warmest year since 1850. Empty for a year that is not over"),
                ("mean_10y_c", _NUM, "Mean of this year and the nine before, °C warmer than 1850 to 1900"),
                ("land_warmer_c", _NUM, "The same for land alone, °C warmer than 1850 to 1900"),
                ("ocean_warmer_c", _NUM, "The same for the surface of the oceans alone"),
                ("arctic_warmer_c", _NUM, "The same for the Arctic, 60°N to 90°N"),
                ("co2_ppm", _NUM, "CO2 in the air on Mauna Loa, mean of the year, parts per million. Since 1959"),
                ("co2_change_ppm", _NUM, "CO2 against the year before, parts per million"),
                ("methane_ppb", _NUM, "Methane in the air, mean of the planet, parts per billion. Since 1984"),
                ("nitrous_oxide_ppb", _NUM, "Nitrous oxide in the air, mean of the planet, ppb. Since 2001"),
                (
                    "arctic_ice_september_million_km2",
                    _NUM,
                    "Sea ice of the Arctic in September, its lowest month, million km². Since 1979",
                ),
                (
                    "antarctic_ice_february_million_km2",
                    _NUM,
                    "Sea ice of the Antarctic in February, its lowest month, million km². Since 1979",
                ),
                (
                    "sea_level_rise_since_1993_mm",
                    _NUM,
                    "Level of the oceans against 1993, mm. The source has not published it since February 2025",
                ),
            ],
            1,
            "How the whole planet changes, one row for each year since 1850: temperature, CO2 and methane in the air, "
            f"sea ice and sea level. For global warming, start here. {CREDIT}",
            rules.YEAR,
        ),
        (
            "gld_planet.fct_temperature_month",
            [
                _ZONE,
                _SURFACE,
                _MONTH,
                _ZONE_NAME,
                _YEAR,
                ("warmer_than_1850_1900_c", _NUM, f"{_WARMER}, of the same month of the year"),
                ("warmer_than_1991_2020_c", _NUM, _RECENT),
                ("warmest_rank", _INT, "1 is the warmest of all Januaries, Februaries and so on since 1850"),
            ],
            3,
            f"Temperature of the planet, its halves and belts in each month since 1850. {_NOAA_T}",
            rules.TEMPERATURE_MONTH,
        ),
        (
            "gld_planet.fct_temperature_year",
            [
                _ZONE,
                _SURFACE,
                _YEAR,
                _ZONE_NAME,
                _MONTHS,
                _WHOLE,
                ("warmer_than_1850_1900_c", _NUM, _WARMER),
                ("warmer_than_1991_2020_c", _NUM, _RECENT),
                ("mean_10y_c", _NUM, "Mean of this year and the nine before, °C warmer than 1850 to 1900"),
                ("warmest_rank", _INT, "1 is the warmest year since 1850. Empty for a year that is not over"),
            ],
            3,
            f"Temperature of the planet, its halves and belts in each year since 1850. {_NOAA_T}",
            rules.TEMPERATURE_YEAR,
        ),
        (
            "gld_planet.fct_gas_month",
            [
                ("gas", _TEXT, "CO2, CH4 (methane) or N2O (nitrous oxide). Never add them up"),
                (
                    "zone_code",
                    _TEXT,
                    "mauna_loa (CO2 since 1958) or globe (CO2 since 1979, the others). Filter on one. Joins to "
                    "dim_zone",
                ),
                _MONTH,
                ("gas_name", _TEXT, "Carbon dioxide, Methane or Nitrous oxide"),
                _ZONE_NAME,
                _YEAR,
                ("amount", _NUM, "Amount in the air, in unit. It goes up and down with the seasons"),
                ("without_seasons", _NUM, "Amount without the seasons. To compare different months, use this"),
                ("unit", _TEXT, "ppm (parts per million, CO2) or ppb (parts per billion, the others)"),
                ("change_1y", _NUM, "Against the same month one year before, in unit"),
                ("change_10y", _NUM, "Against the same month ten years before, in unit"),
            ],
            3,
            "Greenhouse gases in the air by month: CO2 since 1958, methane since 1983, nitrous oxide since 2001. "
            f"{_NOAA_G}",
            rules.GAS_MONTH,
        ),
        (
            "gld_planet.fct_sea_ice_month",
            [
                ("zone_code", _TEXT, "northern_half or southern_half. Joins to dim_zone"),
                _MONTH,
                ("sea", _TEXT, "Arctic or Antarctic"),
                _YEAR,
                ("extent_million_km2", _NUM, "Sea with at least 15% ice, million km². The usual measure"),
                ("area_million_km2", _NUM, "Ice alone, without the water between it, million km²"),
                ("vs_1981_2010_pct", _NUM, "Extent against the mean of this month in 1981 to 2010, %"),
                ("smallest_rank", _INT, "1 is the smallest extent of all Januaries, Februaries and so on since 1978"),
            ],
            2,
            "Sea ice of the Arctic and the Antarctic in each month since November 1978. It is lowest in September in "
            f"the Arctic and in February in the Antarctic, so compare the same month. {_NSIDC}",
            rules.ICE_MONTH,
        ),
        (
            "gld_planet.fct_sea_level_month",
            [
                _MONTH,
                _YEAR,
                ("rise_since_1993_mm", _NUM, "Level of the oceans against the mean of 1993, mm, without the seasons"),
                ("change_10y_mm", _NUM, "Against the same month ten years before, mm"),
            ],
            1,
            "Level of the oceans from satellites, by month since December 1992, mean of the planet between 66°S and "
            f"66°N. The source has published nothing after February 2025. {_LSA}",
            rules.SEA_LEVEL_MONTH,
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
    ensure_namespace(ctx.catalog, "brz_planet", {"comment": f"Bronze: how the planet changes, as delivered. {CREDIT}"})
    comment = {"comment": f"Lines with figures of the newest files, as delivered. {CREDIT}"}
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties=comment)
    s = get_settings()
    urls = source.Urls(
        *(u.rstrip("/") for u in (s.global_temperature_url, s.gases_url, s.sea_ice_url, s.sea_level_url)),
    )
    with source.client(transport) as http:
        rows = source.lines(http, source.files(http, urls, wait_s), wait_s)
    columns = "series, part, zone, file, line, text"
    con = duckdb.connect()
    con.register("now", rows)
    con.register("before", ctx.sql(f"SELECT {columns} FROM {_t(RAW)}"))  # noqa: S608
    # The newest months of older files are corrected, so all files are read, and kept if a line is new.
    ((new,),) = con.sql(
        f"SELECT count(*) FROM (SELECT {columns} FROM now EXCEPT SELECT {columns} FROM before)"
    ).fetchall()
    ctx.lineage(SOURCES, [RAW])
    if new:
        tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    return StepOutcome(rows_in=rows.num_rows, rows_out=new, message=f"{new} of {rows.num_rows} lines are new")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_planet", {"comment": f"Silver: how the planet changes, typed. {CREDIT}"})
    comment = f"Each measure by zone and month. {CREDIT}"
    tbl = ensure_table(ctx.catalog, READINGS, SILVER_SCHEMA, properties={"comment": comment})
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(READINGS)}").to_pylist()[0]["n"]  # noqa: S608
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT series, part, zone, text FROM {_t(RAW)}"))  # noqa: S608
    con.execute(f"CREATE TABLE readings AS {sql.SILVER_SQL}")
    ((good, twice, lacking, series),) = con.sql(
        "SELECT sum(n)::BIGINT, sum(n - months)::BIGINT, max(expected - months), count(*) FROM (SELECT count(*) AS n, "
        "count(DISTINCT month) AS months, date_diff('month', min(month), max(month)) + 1 AS expected FROM readings "
        "GROUP BY measure, zone_code, part)"
    ).fetchall()
    # The temperature of the planet lies between those of its halves.
    ((apart,),) = con.sql(
        "SELECT count(*) FILTER (abs(g.value - (n.value + s.value) / 2) > 0.05) FROM readings g "
        "JOIN readings n ON n.month = g.month AND n.measure = g.measure AND n.zone_code = 'northern_half' "
        "JOIN readings s ON s.month = g.month AND s.measure = g.measure AND s.zone_code = 'southern_half' "
        "WHERE g.measure = 'temperature' AND g.zone_code = 'globe' AND g.part = 'land_ocean'"
    ).fetchall()
    checks = [
        ctx.quality(READINGS, "one reading for each month", twice == 0, twice, 0),
        ctx.quality(READINGS, "no large gap in a series", lacking <= MAY_LACK, lacking, f"at most {MAY_LACK} months"),
        ctx.quality(READINGS, "the halves of the planet fit to the whole", apart == 0, apart, 0),
        ctx.quality(READINGS, "no large part got lost", good >= KEPT * before, good, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{twice} readings are there twice, a series lacks {lacking} months, {apart} months do not fit to those of "
            f"the halves, and {good} readings came where {before} were before"
        )
    rows = con.sql("SELECT * FROM readings").to_arrow_table()
    tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [READINGS])
    return StepOutcome(rows_in=good, rows_out=good, message=f"{good:,} readings of {series} series")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_planet", {"comment": f"Gold: how the planet changes. {CREDIT}"})
    con = duckdb.connect()
    con.register("readings", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(READINGS)}"))  # noqa: S608
    con.execute("CREATE TABLE zones (zone_code TEXT, zone TEXT, kind TEXT, latitude_from DOUBLE, latitude_to DOUBLE)")
    con.executemany("INSERT INTO zones VALUES (?, ?, ?, ?, ?)", list(sql.ZONES))
    con.execute(sql.PREPARE_SQL)
    ready = {ZONE: con.sql("SELECT * FROM zones ORDER BY 1").to_arrow_table()}
    for name, query in sql.SQL.items():
        con.execute(f"CREATE TABLE {name} AS {query}")
        ready[f"gld_planet.{name}"] = con.sql(f"SELECT * FROM {name}").to_arrow_table()  # noqa: S608
    ready[YEAR] = con.sql(sql.YEAR_SQL).to_arrow_table()
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([READINGS], list(GOLD))
    ((year, warmer),) = con.sql(
        "SELECT max(year), arg_max(warmer_than_1850_1900_c, year) FROM fct_temperature_year "
        "WHERE is_whole AND zone_code = 'globe' AND surface = 'land_ocean'"
    ).fetchall()
    return StepOutcome(
        rows_in=sum(data.num_rows for data in ready.values()),
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(YEAR).current_snapshot().snapshot_id,
        message=f"{year} was {warmer} °C warmer than 1850 to 1900",
    )


pipeline = Pipeline(
    name="planet_medallion",
    title="How the planet changes: Bronze → Silver → Gold",
    description="Loads the temperature of the planet, its halves and six belts since 1850, CO2, methane and nitrous "
    "oxide in the air since 1958, sea ice since 1978 and the level of the oceans since 1992, from NOAA and the "
    "National Snow and Ice Data Center. Builds a location dimension of zones, how much warmer it is than in 1850 to "
    "1900, ranks, and one row for each year with everything in Gold.",
    domain="planet",
    example="How much sea ice is left in the Arctic in September?",
    refresh=Refresh("30 10 * * 2"),
    joins=tuple(
        Join(f"gld_planet.{t}", ZONE, "zone_code")
        for t in ("fct_temperature_month", "fct_temperature_year", "fct_gas_month", "fct_sea_ice_month")
    ),
    topics=(
        "planet",
        "the earth",
        "global temperature",
        "global temperatures",
        "temperature of the world",
        "world gotten warmer",
        "world got warmer",
        "world warming",
        "sea ice",
        "arctic",
        "antarctic",
        "antarctica",
        "sea level",
        "sea levels",
        "in the air",
        "in the atmosphere",
        "nitrous oxide",
        "mauna loa",
    ),
    steps=[
        Step("ingest", "Download the files", ingest, SOURCES, [RAW]),
        Step("refine", "Read the figures and check that no month is missing", refine, [RAW], [READINGS]),
        Step(
            "build_gold",
            "Compare with 1850 to 1900, rank and put the years together",
            build_gold,
            [READINGS],
            list(GOLD),
        ),
    ],
)
