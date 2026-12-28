"""Roads medallion pipeline: every deadly crash on the roads of the USA since 1975 and every vehicle recall since 1966 →
Bronze → Silver → Gold (ADR-0181).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_roads.*_raw``                the kept columns as delivered, as text, one partition for each file
* ``slv_roads.crashes``              one row for each crash, with one meaning of each code for all years
* ``slv_roads.deaths``               people who died, in groups by year, state, road user, age and sex
* ``slv_roads.recalls``, ``recalled``  recalls, and the models they are about
* ``gld_roads.fct_crash``            one row for each crash
* ``gld_roads.fct_year``, ``fct_month``, ``fct_state_year``, ``fct_county_year``   deaths and what was behind them,
  by year and by state also for each 100,000 people when ``gld_us_counties`` is there
* ``gld_roads.fct_deaths_year``      who died: road user, age and sex
* ``gld_roads.fct_recall``, ``fct_recalled_model``   each recall, and the models it is about
* ``gld_roads.fct_recall_year``, ``fct_maker_year``   recalls by year, by kind and by maker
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

RAW = {kind: f"brz_roads.{kind}_raw" for kind in source.CRASH_KINDS}
RECALLS_RAW = "brz_roads.recalls_raw"
CRASHES, DEATHS = "slv_roads.crashes", "slv_roads.deaths"
RECALLS, RECALLED = "slv_roads.recalls", "slv_roads.recalled"
CRASH, YEAR, MONTH = "gld_roads.fct_crash", "gld_roads.fct_year", "gld_roads.fct_month"
STATE_YEAR, COUNTY_YEAR = "gld_roads.fct_state_year", "gld_roads.fct_county_year"
DEATHS_YEAR = "gld_roads.fct_deaths_year"
RECALL, RECALLED_MODEL = "gld_roads.fct_recall", "gld_roads.fct_recalled_model"
RECALL_YEAR, MAKER_YEAR = "gld_roads.fct_recall_year", "gld_roads.fct_maker_year"
PEOPLE = "gld_us_counties.fct_state_year"
SOURCE = "https://static.nhtsa.gov"
CREDIT = "Source: US National Highway Traffic Safety Administration"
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
    ident: _schema(
        [
            ("part", _TEXT, "File it is from: the year of the crashes, or which file of recalls"),
            ("version", _TEXT, "When the file was changed"),
            *((column, _TEXT, "As delivered") for column in kept),
            *_META,
        ]
    )
    for ident, kept in {
        **{RAW[kind]: details.kept.split() for kind, details in source.CRASH_KINDS.items()},
        RECALLS_RAW: source.RECALL_KEPT,
    }.items()
}

_YEAR: Column = ("year", _INT, "Year of the crash")
_STATE: Column = ("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state")
_COUNTY: Column = (
    "county_code",
    _TEXT,
    "Number of the county (FIPS), five digits. Renamed counties have the number of today. Joins to dim_county",
)
_ON_FOOT: Column = ("pedestrian_deaths", _LONG, "Pedestrians who died")
_ON_BICYCLE: Column = ("cyclist_deaths", _LONG, "Cyclists who died")
_ON_MOTORCYCLE: Column = ("motorcyclist_deaths", _LONG, "Riders and passengers of motorcycles who died")
_CRASHES: Column = ("crashes", _LONG, "Crashes in which somebody died within 30 days")
_DEATHS: Column = ("deaths", _LONG, "People who died")
_CRASH: list[Column] = [
    ("crash_id", _LONG, "Year and number of the crash in the source"),
    _YEAR,
    ("month", _DATE, "First day of the month"),
    ("day", _DATE, "Day of the crash. Empty: not known"),
    ("hour", _INT, "Hour of the day, 0 to 23, local time. Empty: not known"),
    _STATE,
    _COUNTY,
    ("latitude", _NUM, "Since 2001"),
    ("longitude", _NUM, "Since 2001"),
    ("area", _TEXT, "city or country: whether the road is urban or rural. The borders moved with the census"),
    ("light", _TEXT, f"One of {', '.join(sql.LIGHTS)}"),
    ("weather", _TEXT, f"One of {', '.join(sql.WEATHERS)}"),
    ("vehicles", _LONG, "Vehicles in motion"),
    ("people", _LONG, "People in vehicles"),
    ("deaths", _LONG, "People who died. Twelve crashes of before 1986 have none in the source"),
    _ON_FOOT,
    _ON_BICYCLE,
    _ON_MOTORCYCLE,
    (
        "drunk_driver_pct",
        _NUM,
        "How likely a driver had 0.08% alcohol in the blood or more, 0 to 100. Where nobody was tested, the NHTSA "
        "estimates it. Since 1982. For a number of deaths add up deaths * drunk_driver_pct / 100",
    ),
    ("hit_and_run", _BOOL, "A driver left"),
    ("speeding", _BOOL, "The police named the speed of a driver as a reason. Since 2009"),
]
_FIGURES: list[Column] = [
    _CRASHES,
    _DEATHS,
    _ON_FOOT,
    _ON_BICYCLE,
    _ON_MOTORCYCLE,
    ("drunk_driver_deaths", _LONG, "In crashes with a driver of 0.08% alcohol or more, estimate. Since 1982"),
    ("drunk_driver_pct", _NUM, "The same as % of all deaths"),
    ("speeding_deaths", _LONG, "In crashes with a driver who was too fast. Since 2009"),
    ("hit_and_run_deaths", _LONG, "In crashes where a driver left"),
    ("dark_pct", _NUM, "Deaths in the dark, on lit roads too, % of all"),
    ("country_pct", _NUM, "Deaths on rural roads, % of those where it is known"),
]
_RATE: list[Column] = [
    ("population", _LONG, "People who live there. Empty when the pipeline of the US counties has not run"),
    ("deaths_per_100k", _NUM, "Deaths for each 100,000 people. Use it to compare states or years"),
]
_ROAD_USER: Column = (
    "road_user",
    _TEXT,
    f"One of: {'; '.join(sql.ROAD_USERS)}. Drivers and passengers together. SUVs of before 1980 count as cars",
)
_AGE: Column = ("age_group", _TEXT, f"One of {', '.join(sql.AGES)}, unknown")
_SEX: Column = ("sex", _TEXT, "male, female or unknown, as in the source")
_RECALL_ID: Column = ("recall_id", _TEXT, "Number of the recall, such as 24V935000")
_REPORTED: Column = ("reported_on", _DATE, "Day on which the maker reported it")
_RECALL_KIND: Column = (
    "kind",
    _TEXT,
    f"{', '.join(sql.RECALL_KINDS.values())} or other. Equipment are parts sold on their own, and airbags of one "
    "supplier, which the car makers recall again: never add up units over kinds",
)
_RECALL: list[Column] = [
    _RECALL_ID,
    _REPORTED,
    ("year", _INT, "Year of the report"),
    ("owners_told_on", _DATE, "Day on which owners were told"),
    _RECALL_KIND,
    ("manufacturer", _TEXT, "Company, with one name for most of its years"),
    ("makes", _TEXT, "Brands, capital letters"),
    ("component", _TEXT, "Group of the part, such as air bags"),
    ("components", _TEXT, "All parts in full"),
    ("units", _LONG, "Vehicles or parts that may have the defect"),
    ("started_by", _TEXT, "manufacturer, or the NHTSA after it asked about a defect or a safety standard"),
    ("standard", _TEXT, "Federal safety standard that was not met, if any"),
    ("do_not_drive", _BOOL, "Owners were told not to drive"),
    ("park_outside", _BOOL, "Owners were told to park outside, as it may burn"),
    ("defect", _TEXT, "What is wrong"),
    ("consequence", _TEXT, "What can happen"),
    ("remedy", _TEXT, "What the maker does"),
]
_RECALLED: list[Column] = [
    _RECALL_ID,
    _REPORTED,
    _RECALL_KIND,
    ("make", _TEXT, "Brand, capital letters, such as FORD"),
    ("model", _TEXT, "Model, capital letters, such as F-150"),
    ("model_year", _INT, "Model year. Empty: not known, or not a vehicle"),
]
SILVER: dict[str, tuple[Schema, str]] = {
    CRASHES: (_schema([*_CRASH, *_META], key=1), "Deadly crashes, one row each"),
    DEATHS: (
        _schema([_YEAR, _STATE, _ROAD_USER, _AGE, _SEX, _DEATHS, *_META]),
        "People who died in crashes, in groups",
    ),
    RECALLS: (_schema([*_RECALL, *_META], key=1), "Recalls, one row each"),
    RECALLED: (_schema([*_RECALLED, *_META]), "Models of each recall"),
}
_WHOLE: Column = ("is_whole", _BOOL, "The year is over. Do not compare one that is not with others")
_UNITS: Column = ("units", _LONG, "Vehicles or parts. One that was recalled twice counts twice")
_FEW = "Since 1975. A crash counts when somebody died within 30 days"
# Table: columns, how many of them are the key, comment, SQL, contract. The crashes themselves are copied part by part.
GOLD: dict[str, tuple[Schema, str, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", query, contract)
    for ident, columns, key, comment, query, contract in (
        (
            CRASH,
            _CRASH,
            1,
            "Every deadly crash on US roads, one row each: when, where, light, weather, who died, alcohol, speed. "
            "Nobody is named. Crashes without a death are not in the source, so this cannot tell how dangerous "
            f"something is. {_FEW}",
            "",
            rules.CRASH,
        ),
        (YEAR, [_YEAR, *_FIGURES, *_RATE], 1, f"US road deaths by year. {_FEW}", sql.YEAR_SQL, rules.YEAR),
        (
            MONTH,
            [
                ("month", _DATE, "First day of the month"),
                _YEAR,
                _CRASHES,
                _DEATHS,
                _ON_FOOT,
                _ON_MOTORCYCLE,
                ("deaths_per_day", _NUM, "Deaths by day of the month, to compare months of different length"),
            ],
            1,
            f"US road deaths by month. {_FEW}",
            sql.MONTH_SQL,
            rules.MONTH,
        ),
        (
            STATE_YEAR,
            [_STATE, _YEAR, ("state_name", _TEXT, "State such as Texas"), *_FIGURES, *_RATE],
            2,
            "US road deaths by state and year, also for each 100,000 people, which tells where driving is most "
            f"dangerous. {_FEW}",
            sql.STATE_YEAR_SQL,
            rules.STATE_YEAR,
        ),
        (
            COUNTY_YEAR,
            [_COUNTY, _YEAR, _STATE, _CRASHES, _DEATHS, _ON_FOOT],
            2,
            f"US road deaths by county and year. A county without a row had none in that year. {_FEW}",
            sql.COUNTY_YEAR_SQL,
            rules.COUNTY_YEAR,
        ),
        (
            DEATHS_YEAR,
            [_YEAR, _ROAD_USER, _AGE, _SEX, _DEATHS],
            4,
            f"Who died on US roads, by year, road user, age and sex. {_FEW}",
            sql.DEATHS_YEAR_SQL,
            rules.DEATHS_YEAR,
        ),
        (
            RECALL,
            _RECALL,
            1,
            "Every recall of vehicles, tires, child seats and parts in the USA since 1966, with defect and remedy",
            "SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {recalls} ORDER BY recall_id",
            rules.RECALL,
        ),
        (
            RECALLED_MODEL,
            _RECALLED,
            0,
            "Brands, models and model years of each recall. Count distinct recall_id. How many units a recall has is "
            "in fct_recall, for all its models together",
            "SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {recalled} ORDER BY make, model, model_year, recall_id",
            rules.RECALLED_MODEL,
        ),
        (
            RECALL_YEAR,
            [
                ("year", _INT, "Year of the report"),
                _RECALL_KIND,
                _WHOLE,
                ("recalls", _LONG, "Number of recalls"),
                _UNITS,
                ("do_not_drive_recalls", _LONG, "Recalls where owners were told not to drive. Marked since about 2015"),
            ],
            2,
            "Recalls by year and kind",
            sql.RECALL_YEAR_SQL,
            rules.RECALL_YEAR,
        ),
        (
            MAKER_YEAR,
            [
                ("manufacturer", _TEXT, "Company"),
                ("year", _INT, "Year of the report"),
                _WHOLE,
                ("recalls", _LONG, "Number of recalls"),
                _UNITS,
            ],
            2,
            "Recalls of vehicles by company and year. A company that sells more recalls more",
            sql.MAKER_YEAR_SQL,
            rules.MAKER_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    first, newest = int(params.get("first_year") or source.FIRST_YEAR), (today or dt.datetime.now(dt.UTC).date()).year
    if not source.FIRST_YEAR <= first <= newest - 2:
        raise ValueError(f"first_year must be a year from {source.FIRST_YEAR} to {newest - 2}")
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
    ensure_namespace(ctx.catalog, "brz_roads", {"comment": f"Bronze: US crashes and recalls as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered, without the columns that nothing here needs. {CREDIT}"}
    for ident, schema in RAW_SCHEMAS.items():
        ensure_table(ctx.catalog, ident, schema, BY_FILE, properties=comment)
    url, newest, loaded = (
        get_settings().roads_url.rstrip("/"),
        (today or dt.datetime.now(dt.UTC).date()).year - 1,
        0,
    )
    # The crashes of a year are stored last, so that a year that was stored in part is loaded again.
    kinds = sorted(RAW, key=lambda kind: kind == "crashes")
    known = _parts(ctx, RAW["crashes"])
    with source.client(transport) as http:
        for year in range(first_year(ctx.params, today), newest + 1):
            # The file of a year comes more than a year after its end.
            file = source.crashes(http, url, year, known.get(str(year)), year >= newest - 1, wait_s)
            if file is None:
                continue
            for kind in kinds:
                if kind in file.tables:
                    _store(ctx, RAW[kind], str(year), file.version, file.tables[kind])
                    loaded += file.tables[kind].num_rows
            ctx.log(f"{year}: {file.tables['crashes'].num_rows} crashes, {file.tables['deaths'].num_rows} deaths")
        known = _parts(ctx, RECALLS_RAW)
        for part in source.RECALL_FILES:
            if (file := source.recalls(http, url, part, known.get(part), wait_s)) is not None:
                _store(ctx, RECALLS_RAW, part, file.version, file.tables["recalls"])
                loaded += file.tables["recalls"].num_rows
                ctx.log(f"Recalls {part}: {file.tables['recalls'].num_rows} rows")
    ctx.lineage([SOURCE], [*RAW.values(), RECALLS_RAW])
    message = f"{loaded} rows" if loaded else "no file has changed"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_roads", {"comment": f"Silver: checked US crashes and recalls. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        for ident, (schema, comment) in SILVER.items()
    }
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}
    years = [int(part) for part in _parts(ctx, RAW["crashes"])]
    groups: list[pa.Table] = []
    wrong: list[int] = []

    def ready(con: duckdb.DuckDBPyConnection, query: str) -> pa.Table:
        return con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params=stamps,
        ).to_arrow_table()

    def crashes() -> Iterable[pa.Table]:
        waiting: list[pa.Table] = []
        for year in years:
            con = duckdb.connect()
            for kind, ident in RAW.items():
                kept = [c for c in source.CRASH_KINDS[kind].kept.split() if c != "year"]
                query = f"SELECT {', '.join(kept)}, part::INT AS year FROM {_t(ident)} WHERE part = '{year}'"  # noqa: S608
                con.register(f"{kind}_raw", ctx.sql(query))
            con.execute(f"CREATE TABLE people AS {sql.PEOPLE_SQL}")
            con.execute(f"CREATE TABLE crashes AS {sql.CRASHES_SQL}")
            groups.append(ready(con, sql.DEATHS_SQL))
            ((said, counted, placed, rows),) = con.sql(
                "SELECT sum(deaths), sum(counted), count(state_code), count(*) FROM crashes"
            ).fetchall()
            # The number of deaths of each crash is in one file, and the people who died are in another.
            if said != counted or placed != rows:
                wrong.append(year)
            waiting.append(ready(con, "SELECT * EXCLUDE (st_case, counted) FROM crashes ORDER BY crash_id"))
            if len(waiting) == TOGETHER or year == years[-1]:
                yield pa.concat_tables(waiting)
                waiting = []
        if not ctx.quality(CRASHES, "each death is in both files", not wrong, wrong, "no year"):
            raise DataQualityError(f"The files do not fit together: the deaths of {wrong} are not those of the crashes")

    good = _rebuild(ctx, tables[CRASHES], crashes())
    done = {"olh.run_id": ctx.run_id}
    tables[DEATHS].overwrite(conform(pa.concat_tables(groups), tables[DEATHS]), snapshot_properties=done)
    con = duckdb.connect()
    con.register("recalls_raw", ctx.sql(f"SELECT {', '.join(source.RECALL_KEPT)} FROM {_t(RECALLS_RAW)}"))  # noqa: S608
    counts = {}
    for ident, query in ((RECALLS, sql.RECALLS_SQL), (RECALLED, sql.RECALLED_SQL)):
        data = ready(con, query)
        tables[ident].overwrite(conform(data, tables[ident]), snapshot_properties=done)
        counts[ident] = data.num_rows
    ctx.lineage([*RAW.values(), RECALLS_RAW], list(SILVER))
    return StepOutcome(
        rows_in=good + counts[RECALLED],
        rows_out=good + counts[RECALLED],
        message=f"{good} crashes in {len(years)} years, {counts[RECALLS]} recalls",
    )


def _people(ctx: StepContext) -> Any:
    """The people of each state and year, if the pipeline of the US counties has loaded them."""
    if ctx.catalog.table_exists(PEOPLE):
        return ctx.sql(f"SELECT state_code, year, population FROM {_t(PEOPLE)}")  # noqa: S608
    ctx.log(f"{PEOPLE} is not there, so deaths per 100,000 people stay empty", "WARNING")
    return pa.schema([("state_code", pa.string()), ("year", pa.int32()), ("population", pa.int64())]).empty_table()


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_roads", {"comment": f"Gold: US road deaths and vehicle recalls. {CREDIT}"})
    con = duckdb.connect()
    con.register("deaths", ctx.sql(f"SELECT * FROM {_t(DEATHS)}"))  # noqa: S608
    con.register("recalls", ctx.sql(f"SELECT * FROM {_t(RECALLS)}"))  # noqa: S608
    con.register("recalled", ctx.sql(f"SELECT * FROM {_t(RECALLED)}"))  # noqa: S608
    con.register("people", _people(ctx))
    names = ", ".join(name for name, _, _ in _CRASH)
    crashes = ctx.sql(f"SELECT {names} FROM {_t(CRASHES)} ORDER BY crash_id")  # noqa: S608
    con.register("crash", crashes)
    validate(ctx, CRASH, rules.CRASH, crashes)
    ready = {CRASH: crashes}
    places = {name: name for name in ("crash", "deaths", "recalls", "recalled", "people")}
    for ident, (_, _, query, contract) in GOLD.items():
        if ident != CRASH:
            ready[ident] = con.sql(query.format_map(places)).to_arrow_table()
            validate(ctx, ident, contract, ready[ident])
    total = sum(ready[YEAR]["deaths"].to_pylist())
    for ident in (STATE_YEAR, DEATHS_YEAR):
        found = sum(ready[ident]["deaths"].to_pylist())
        if not ctx.quality(ident, "has every death once", found == total, found, str(total)):
            raise DataQualityError(f"{ident} counts {found} deaths instead of {total}")
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([*SILVER, *([PEOPLE] if ctx.catalog.table_exists(PEOPLE) else [])], list(GOLD))
    return StepOutcome(
        rows_in=crashes.num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(CRASH).current_snapshot().snapshot_id,
        message=f"{total} deaths in {crashes.num_rows} crashes, {ready[RECALL].num_rows} recalls",
    )


pipeline = Pipeline(
    name="roads_medallion",
    title="US road deaths and vehicle recalls: Bronze → Silver → Gold",
    description="Loads every deadly crash on the roads of the USA since 1975, 1.9 million, with place, hour, light, "
    "weather, who died, alcohol and speed, and every recall of a vehicle, tire or child seat since 1966 with its "
    "defect. Builds figures by year, month, state, county, road user, age and maker in Gold. Run "
    "us_counties_medallion first for deaths by 100,000 people.",
    domain="roads",
    example="In which states are the most pedestrians killed?",
    refresh=Refresh("30 7 * * 2"),
    headlines=(
        Headline("People killed on US roads in a year", YEAR, "deaths", "year", "people"),
        Headline(
            "Vehicles recalled in the USA in a year",
            RECALL_YEAR,
            "units",
            "year",
            "vehicles",
            "kind = 'vehicle' AND is_whole",
        ),
    ),
    joins=(
        Join(CRASH, "gld_us_banks.dim_state", "state_code"),
        Join(CRASH, "gld_us_counties.dim_county", "county_code"),
        Join(STATE_YEAR, "gld_us_banks.dim_state", "state_code"),
        Join(COUNTY_YEAR, "gld_us_counties.dim_county", "county_code"),
        Join(RECALLED_MODEL, RECALL, "recall_id"),
    ),
    topics=(
        "road deaths",
        "road death",
        "traffic deaths",
        "traffic",
        "car crash",
        "car crashes",
        "car accident",
        "car accidents",
        "crashes",
        "pedestrian",
        "pedestrians",
        "cyclists",
        "motorcycle",
        "motorcycles",
        "drunk driving",
        "speeding",
        "hit and run",
        "vehicle recall",
        "vehicle recalls",
        "recall",
        "recalls",
        "recalled",
        "road safety",
        "dangerous to drive",
        "dangerous roads",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First year of crashes to load, 1975 or later. Recalls are always loaded in full. Files that did not "
            "change are not loaded again",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], [*RAW.values(), RECALLS_RAW]),
        Step(
            "refine",
            "Give each code one meaning for all years, check that every death is in both files",
            refine,
            [*RAW.values(), RECALLS_RAW],
            list(SILVER),
        ),
        Step("build_gold", "Build crashes, recalls and all figures", build_gold, [*SILVER, PEOPLE], list(GOLD)),
    ],
)
