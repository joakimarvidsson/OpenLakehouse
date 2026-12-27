"""Climate pipeline: temperature, rain and drought in each county and state of the USA in each month since 1895 →
Bronze → Silver → Gold (ADR-0207).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_climate.months_raw``           the lines of the ten files as delivered, as text, one partition for each file
* ``slv_climate.county_months``, ``state_months``   checked, in degrees Celsius and millimeters
* ``gld_climate.fct_county_month``, ``fct_state_month``, ``fct_usa_month``   each month against what is normal
* ``gld_climate.fct_county_year``, ``fct_state_year``, ``fct_usa_year``      each year, and its rank
* ``gld_climate.fct_county_climate``   what is normal in a county, how it has changed, and its records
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
    NestedField,
    StringType,
    TimestamptzType,
)

from . import places, rules, source
from . import transforms as sql

RAW = "brz_climate.months_raw"
COUNTY_MONTHS, STATE_MONTHS = "slv_climate.county_months", "slv_climate.state_months"
COUNTY_MONTH, COUNTY_YEAR = "gld_climate.fct_county_month", "gld_climate.fct_county_year"
STATE_MONTH, STATE_YEAR = "gld_climate.fct_state_month", "gld_climate.fct_state_year"
USA_MONTH, USA_YEAR = "gld_climate.fct_usa_month", "gld_climate.fct_usa_year"
COUNTY = "gld_climate.fct_county_climate"
SOURCE = "https://www.ncei.noaa.gov/products/land-based-station/us-climate-divisions"
CREDIT = "Source: NOAA National Centers for Environmental Information, nClimDiv"
TOGETHER = 20  # years in one file of a table

Column = tuple[str, Any, str]
_TEXT, _INT, _NUM, _BOOL, _DATE = StringType(), IntegerType(), DoubleType(), BooleanType(), DateType()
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
RAW_SCHEMA = _schema(
    [
        ("part", _TEXT, "Which figure, and whether of counties or of states"),
        ("version", _TEXT, "Name of the file, with the day on which it was made"),
        ("place", _TEXT, "Number of the county or state in the source, which is not that of the Census Bureau"),
        ("year", _TEXT, "Year"),
        *(
            (month, _TEXT, "As delivered: Fahrenheit, inches or index. Negative nines are missing")
            for month in source.MONTHS
        ),
        *_META,
    ]
)

_NORMAL = f"the mean of {sql.NORMAL[0]} to {sql.NORMAL[1]}"
_COUNTY_CODE: Column = (
    "county_code",
    _TEXT,
    "Number of the county (FIPS), five digits. Connecticut has its eight counties of before 2022. Joins to dim_county",
)
_COUNTY: Column = ("county", _TEXT, "County and state, such as Cook, Illinois")
_STATE: Column = ("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state")
_MONTH: Column = ("month", _DATE, "First day of the month")
_YEAR: Column = ("year", _INT, "Year")
_MEASURED: list[Column] = [
    ("temperature_c", _NUM, "Mean temperature, degrees Celsius"),
    ("high_c", _NUM, "Mean of the highest temperature of each day, degrees Celsius"),
    ("low_c", _NUM, "Mean of the lowest temperature of each day, degrees Celsius"),
    ("precipitation_mm", _NUM, "Rain and melted snow, millimeters"),
    (
        "drought_index",
        _NUM,
        "Palmer Drought Severity Index: -3 and below is severe drought, 0 is normal, above 3 is very wet. Empty for "
        "Alaska and Hawaii",
    ),
]
_WARMER: Column = (
    "warmer_by_c",
    _NUM,
    f"Degrees Celsius above {_NORMAL} of the same place and months. Negative: colder. To compare places and times",
)
_RAIN_PCT: Column = ("precipitation_pct", _NUM, f"Precipitation as % of {_NORMAL}. 100 is normal")
_FIGURES: list[Column] = [_MEASURED[0], _WARMER, *_MEASURED[1:4], _RAIN_PCT, _MEASURED[4]]
_SOIL: Column = ("soil", _TEXT, f"What the drought index means. One of: {', '.join(sql.SOIL)}")
_MONTHLY = [_MONTH, _YEAR, *_FIGURES, _SOIL]
_YEARLY: list[Column] = [
    _YEAR,
    ("is_whole", _BOOL, "All 12 months are there. Do not compare temperature or rain of a year that is not whole"),
    ("months", _INT, "Months that are there"),
    *_FIGURES,
    ("drought_months", _INT, "Months of severe or extreme drought, index -3 and below. Empty for Alaska and Hawaii"),
    ("warmest_rank", _INT, "1: the warmest whole year of this place since the first"),
    ("wettest_rank", _INT, "1: the wettest whole year of this place since the first"),
]
_DRY: Column = (
    "dry_counties_pct",
    _NUM,
    "Counties in severe or extreme drought, % of the counties of the 48 states. Of a year: the mean of its months",
)


def _without_drought(columns: list[Column]) -> list[Column]:
    """The source's index for the whole country treats it as one place, and says "extreme drought" when a third of it is
    dry. How many counties are dry says more."""
    return [c for c in columns if c[0] not in ("drought_index", "soil", "drought_months")]


_SINCE = "Since 1895, Alaska since 1925, Hawaii since 1991"
_OWN = "The mean of the area, estimated from weather stations on a grid of 5 km, corrected for stations that moved"
SILVER: dict[str, tuple[Schema, str]] = {
    COUNTY_MONTHS: (
        _schema([_COUNTY_CODE, _MONTH, _YEAR, _COUNTY, _STATE, *_MEASURED, *_META], key=2),
        "Climate of each county in each month",
    ),
    STATE_MONTHS: (
        _schema(
            [
                ("state_code", _TEXT, "State such as TX. US are the 48 states without Alaska and Hawaii together"),
                _MONTH,
                _YEAR,
                *_MEASURED,
                *_META,
            ],
            key=2,
        ),
        "Climate of each state and of the 48 states together in each month",
    ),
}
_48 = "the 48 states without Alaska and Hawaii"
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            COUNTY_MONTH,
            [_COUNTY_CODE, _MONTH, _COUNTY, _STATE, *_MONTHLY[1:]],
            2,
            f"Temperature, rain and drought of each US county in each month. {_SINCE}. {_OWN}",
            rules.COUNTY_MONTH,
        ),
        (
            COUNTY_YEAR,
            [_COUNTY_CODE, _YEAR, _COUNTY, _STATE, *_YEARLY[1:]],
            2,
            f"Temperature, rain and drought of each US county in each year, with its rank. {_SINCE}",
            rules.COUNTY_YEAR,
        ),
        (
            STATE_MONTH,
            [_STATE, _MONTH, *_MONTHLY[1:]],
            2,
            f"Temperature, rain and drought of each US state in each month. {_SINCE}. For the country: fct_usa_month",
            rules.STATE_MONTH,
        ),
        (
            STATE_YEAR,
            [_STATE, *_YEARLY],
            2,
            f"Temperature, rain and drought of each US state in each year, with its rank. {_SINCE}. For the country: "
            "fct_usa_year",
            rules.STATE_YEAR,
        ),
        (
            USA_MONTH,
            [*_without_drought(_MONTHLY), _DRY],
            1,
            f"Temperature, rain and drought of the USA in each month since 1895: {_48}",
            rules.USA_MONTH,
        ),
        (
            USA_YEAR,
            [*_without_drought(_YEARLY), _DRY],
            1,
            f"Temperature, rain and drought of the USA in each year since 1895, with its rank: {_48}",
            rules.USA_YEAR,
        ),
        (
            COUNTY,
            [
                _COUNTY_CODE,
                _COUNTY,
                _STATE,
                ("first_year", _INT, "First whole year"),
                ("last_year", _INT, "Last whole year. Records and changes go up to it"),
                ("normal_temperature_c", _NUM, f"Degrees Celsius, {_NORMAL}"),
                ("normal_precipitation_mm", _NUM, f"Millimeters in a year, {_NORMAL}"),
                (
                    "warming_c_per_decade",
                    _NUM,
                    f"How fast it gets warmer since {sql.TREND_SINCE}, degrees Celsius in ten years. A straight line "
                    "through the whole years. Empty for Hawaii",
                ),
                (
                    "warmer_than_last_century_c",
                    _NUM,
                    f"The last ten whole years against the mean of {sql.CENTURY[0]} to {sql.CENTURY[1]}, degrees "
                    "Celsius. Empty for Alaska and Hawaii",
                ),
                (
                    "wetter_than_last_century_pct",
                    _NUM,
                    "The same for rain and melted snow, %. Negative: drier. Empty for Alaska and Hawaii",
                ),
                ("warmest_year", _INT, "Year with the highest mean temperature"),
                ("warmest_year_c", _NUM, "Its mean temperature, degrees Celsius"),
                ("coldest_year", _INT, "Year with the lowest mean temperature"),
                ("coldest_year_c", _NUM, "Its mean temperature, degrees Celsius"),
                ("wettest_year", _INT, "Year with the most rain and melted snow"),
                ("wettest_year_mm", _NUM, "Its precipitation, millimeters"),
                ("driest_year", _INT, "Year with the least rain and melted snow"),
                ("driest_year_mm", _NUM, "Its precipitation, millimeters"),
            ],
            1,
            "What the climate of each US county is like, one row each: what is normal, how fast it gets warmer, and "
            "its warmest, coldest, wettest and driest year",
            rules.COUNTY,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def _versions(ctx: StepContext) -> dict[str, str]:
    rows = ctx.sql(f"SELECT DISTINCT part, version FROM {_t(RAW)}")  # noqa: S608
    return {r["part"]: r["version"] for r in rows.to_pylist()}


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


def _spans(first: int, last: int) -> list[tuple[int, int]]:
    return [(start, min(last, start + TOGETHER - 1)) for start in range(first, last + 1, TOGETHER)]


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_climate", {"comment": f"Bronze: US climate as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, BY_FILE, properties={"comment": f"As delivered. {CREDIT}"})
    known, loaded = _versions(ctx), 0
    url = get_settings().climate_url.rstrip("/")
    with source.client(transport) as http:
        for file in source.files(http, url, wait_s):
            if known.get(file.part) == file.name:
                continue
            rows = source.load(http, url, file, wait_s).rows
            now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
            stamps = {"part": file.part, "version": file.name, "_batch_id": ctx.run_id, "_ingested_at": now}
            for name, value in stamps.items():
                rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
            tbl.overwrite(
                conform(rows, tbl),
                overwrite_filter=EqualTo("part", file.part),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
            loaded += rows.num_rows
            ctx.log(f"{file.name}: {rows.num_rows} lines")
    ctx.lineage([SOURCE], [RAW])
    message = f"{loaded} lines" if loaded else "no file has changed"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_climate", {"comment": f"Silver: checked US climate. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        for ident, (schema, comment) in SILVER.items()
    }
    days = {version[-8:] for version in _versions(ctx).values()}
    if not ctx.quality(RAW, "all files are of the same day", len(days) == 1, sorted(days), "one day"):
        raise DataQualityError(f"The files are of different days: {sorted(days)}. Run it again")
    ((first, last),) = (
        tuple(r.values())
        for r in ctx.sql(f"SELECT min(year)::INT AS first, max(year)::INT AS last FROM {_t(RAW)}").to_pylist()  # noqa: S608
    )
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}
    known = {
        "county": pa.Table.from_pylist(places.counties()),
        "state": pa.Table.from_pylist([{"place": k, "state_code": v} for k, v in places.STATE_OF.items()]),
    }
    queries = {
        # The files of states also have regions and river basins. Those are not used.
        "state": sql.MONTHS_SQL.format(keys="state_code", places="JOIN places USING (place)", order="state_code"),
        "county": sql.MONTHS_SQL.format(
            keys="county_code, county, state_code", places="LEFT JOIN places USING (place)", order="county_code"
        ),
    }

    def months(area: str, ident: str) -> Iterable[pa.Table]:
        key, odd, unnamed, gaps = f"{area}_code", [], 0, 0
        for start, end in _spans(first, last):
            con = duckdb.connect()
            con.register("places", known[area])
            for figure in source.FIGURES:
                data = ctx.sql(
                    f"SELECT place, year, {', '.join(source.MONTHS)} FROM {_t(RAW)} "  # noqa: S608
                    f"WHERE part = '{area}_{figure}' AND year BETWEEN '{start}' AND '{end}'"
                )
                con.register(figure, data)
            con.execute(f"CREATE TABLE months AS {queries[area]}")
            odd += con.sql(
                f"SELECT {key}, CAST(month AS VARCHAR) FROM months WHERE is_odd IS DISTINCT FROM false LIMIT 5"  # noqa: S608
            ).fetchall()
            ((lost, holes),) = con.sql(
                f"SELECT (SELECT count(*) FROM months WHERE {key} IS NULL), (SELECT count(*) FROM "  # noqa: S608
                f"(SELECT 1 FROM months WHERE year < {last} GROUP BY {key}, year HAVING count(*) <> 12))"
            ).fetchall()
            unnamed, gaps = unnamed + lost, gaps + holes
            yield con.sql(
                f"SELECT * EXCLUDE (is_odd), $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM months "  # noqa: S608
                f"WHERE {key} IS NOT NULL",
                params=stamps,
            ).to_arrow_table()
        # The commit is not made if one of these stops.
        if not ctx.quality(ident, "each place is known", not unnamed, unnamed, 0):
            raise DataQualityError(f"{unnamed} rows are about counties that this pipeline does not know")
        if not ctx.quality(ident, "the mean temperature lies in the middle of high and low", not odd, odd[:5], "none"):
            raise DataQualityError(f"Temperature or rain of {odd[:5]} is missing or does not fit together")
        if not ctx.quality(ident, "each year before the last has 12 months", not gaps, gaps, 0):
            raise DataQualityError(f"{gaps} years of places have months missing")

    counts = {
        ident: _rebuild(ctx, tables[ident], months(area, ident))
        for area, ident in (("state", STATE_MONTHS), ("county", COUNTY_MONTHS))
    }
    ctx.lineage([RAW], list(SILVER))
    total = sum(counts.values())
    return StepOutcome(
        rows_in=total,
        rows_out=total,
        message=f"{counts[COUNTY_MONTHS]} months of counties, {counts[STATE_MONTHS]} of states",
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_climate", {"comment": f"Gold: climate of the USA. {CREDIT}"})
    con = duckdb.connect()
    con.register("state_months", ctx.sql(f"SELECT * FROM {_t(STATE_MONTHS)}"))  # noqa: S608
    con.register("normals", con.sql(sql.NORMALS_SQL.format(key="state_code", months="state_months")).to_arrow_table())
    names = {"months": "state_months", "normals": "normals", "key": "state_code", "keys": "m.state_code"}
    con.execute(f"CREATE TABLE state_month AS {sql.MONTH_SQL.format(**names)}")
    con.execute(f"CREATE TABLE state_year AS {sql.YEAR_SQL.format(**names)}")
    con.register("dry", ctx.sql(sql.DRY_SQL.format(months=_t(COUNTY_MONTHS))))
    states, usa = f"state_code <> '{places.USA}'", f"state_code = '{places.USA}'"
    ready = {
        ident: con.sql(query).to_arrow_table()
        for ident, query in {
            STATE_MONTH: f"SELECT * FROM state_month WHERE {states} ORDER BY month, state_code",  # noqa: S608
            STATE_YEAR: f"SELECT * FROM state_year WHERE {states} ORDER BY year, state_code",  # noqa: S608
            USA_MONTH: "SELECT m.* EXCLUDE (state_code, drought_index, soil), dry_counties_pct "  # noqa: S608
            f"FROM state_month m JOIN dry USING (month) WHERE {usa} ORDER BY month",
            USA_YEAR: "SELECT y.* EXCLUDE (state_code, drought_index, drought_months), dry_counties_pct "  # noqa: S608
            "FROM state_year y JOIN (SELECT year(month) AS year, round(avg(dry_counties_pct), 1) AS dry_counties_pct "
            f"FROM dry GROUP BY ALL) USING (year) WHERE {usa} ORDER BY year",
        }.items()
    }
    county = {
        "months": _t(COUNTY_MONTHS),
        "normals": "normals",
        "key": "county_code",
        "keys": "m.county_code, m.county, m.state_code",
    }
    normals = ctx.sql(sql.NORMALS_SQL.format(**county))
    yearly = county | {"normals": f"({sql.NORMALS_SQL.format(**county)})"}
    ready[COUNTY_YEAR] = ctx.sql(f"{sql.YEAR_SQL.format(**yearly)} ORDER BY year, county_code")
    con.register("county_year", ready[COUNTY_YEAR])
    ready[COUNTY] = con.sql(sql.COUNTY_SQL.format(years="county_year")).to_arrow_table()
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        for ident, (schema, comment, _) in GOLD.items()
    }
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    years, newest = ready[USA_YEAR]["year"].to_pylist(), ready[USA_MONTH]["month"].to_pylist()[-1]

    def county_months() -> Iterable[pa.Table]:
        for start, end in _spans(years[0], years[-1]):
            con = duckdb.connect()
            con.register("normals", normals)
            con.register(
                "months",
                ctx.sql(f"SELECT * FROM {_t(COUNTY_MONTHS)} WHERE year BETWEEN {start} AND {end}"),  # noqa: S608
            )
            query = sql.MONTH_SQL.format(**county | {"months": "months"})
            data = con.sql(f"{query} ORDER BY m.month, m.county_code").to_arrow_table()
            validate(ctx, COUNTY_MONTH, rules.COUNTY_MONTH, data)
            yield data

    # Everything is checked before the first table changes.
    total = _rebuild(ctx, tables[COUNTY_MONTH], county_months())
    for ident, data in ready.items():
        tables[ident].overwrite(conform(data, tables[ident]), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER), list(GOLD))
    return StepOutcome(
        rows_in=total,
        rows_out=total + sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTY_MONTH).current_snapshot().snapshot_id,
        message=f"{total} months of {ready[COUNTY].num_rows} counties, up to {newest:%B %Y}",
    )


pipeline = Pipeline(
    name="climate_medallion",
    title="US climate since 1895: Bronze → Silver → Gold",
    description="Loads the temperature, the rain and the drought index of each of the 3,142 counties and 50 states of "
    "the USA in each month since 1895, five million rows, from the climate records of the weather agency NOAA. Builds "
    "each month and year against what is normal, the rank of each year, and for each county how fast it gets warmer "
    "and its records in Gold.",
    domain="climate",
    example="Which counties got warmer the fastest since 1970?",
    refresh=Refresh("50 9 * * 3"),
    headlines=(
        Headline(
            f"Temperature of the USA against {_NORMAL}, whole year",
            USA_YEAR,
            "warmer_by_c",
            "year",
            "°C",
            "is_whole",
            digits=2,
        ),
        Headline("US counties in severe drought", USA_MONTH, "dry_counties_pct", "month"),
    ),
    joins=(
        Join(COUNTY_MONTH, "gld_us_counties.dim_county", "county_code"),
        Join(COUNTY_YEAR, "gld_us_counties.dim_county", "county_code"),
        Join(COUNTY, "gld_us_counties.dim_county", "county_code"),
        Join(STATE_MONTH, "gld_us_banks.dim_state", "state_code"),
        Join(STATE_YEAR, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "climate",
        "climate of a county",
        "drought",
        "droughts",
        "driest",
        "wettest",
        "warmest year",
        "hottest year",
        "coldest year",
        "warmest month",
        "hottest month",
        "warming",
        "got warmer",
        "gets warmer",
        "warmer than normal",
        "since 1895",
        "palmer index",
    ),
    steps=[
        Step("ingest", "Download the files if there are new ones", ingest, [SOURCE], [RAW]),
        Step(
            "refine",
            "Convert to Celsius and millimeters, check that temperatures fit together and no month is missing",
            refine,
            [RAW],
            list(SILVER),
        ),
        Step(
            "build_gold", "Compare with what is normal, rank years, find changes", build_gold, list(SILVER), list(GOLD)
        ),
    ],
)
