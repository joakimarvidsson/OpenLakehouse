"""Flights medallion pipeline: every flight of the large US airlines, from the US Bureau of Transportation Statistics
(BTS) → Bronze → Silver → Gold (ADR-0171).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_flights.flights_raw``     28 columns of every flight as delivered, as text, one partition for each month
* ``brz_flights.airlines_raw``    codes and names of airlines, newest list
* ``brz_flights.airports_raw``    airports with a code of three letters, newest list
* ``slv_flights.flights``         checked flights, typed, one partition for each month
* ``slv_flights.rejects``         rows that were set aside, with the reason
* ``gld_flights.dim_airport``     location dimension: airports with city, state and coordinates
* ``gld_flights.dim_airline``     airlines
* ``gld_flights.fct_flight``      one row for each flight: when, where, how late and why
* ``gld_flights.fct_day``, ``fct_month``, ``fct_airline_month``, ``fct_airport_month``, ``fct_route_month``
                                  the same figures counted by day, airline, airport and route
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
from openlakehouse.quality import validate
from pyiceberg.expressions import EqualTo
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
    TimestampType,
    TimestamptzType,
)

from . import source
from . import transforms as sql
from .rules import AIRPORT_CONTRACT, FACT_CONTRACT, FLIGHT_CONTRACT

BRONZE = "brz_flights.flights_raw"
AIRLINES_RAW = "brz_flights.airlines_raw"
AIRPORTS_RAW = "brz_flights.airports_raw"
SILVER = "slv_flights.flights"
REJECTS = "slv_flights.rejects"
DIM_AIRPORT = "gld_flights.dim_airport"
DIM_AIRLINE = "gld_flights.dim_airline"
FLIGHT = "gld_flights.fct_flight"
FACTS = {f"gld_flights.{name}": query for name, query in sql.FACTS.items()}
DAY, MONTH, AIRLINE_MONTH, AIRPORT_MONTH, ROUTE_MONTH = FACTS
SOURCE = "https://transtats.bts.gov"
AIRPORT_SOURCE = "https://ourairports.com/data"
CREDIT = "Source: US Bureau of Transportation Statistics"
FIRST_MONTH = dt.date(1987, 10, 1)
MOST_MONTHS = 120
LATEST_AFTER = 6  # months that the BTS may need to publish one; usually two

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("edition", StringType(), "When the file of the month last changed at the source"),
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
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


# Every table of flights has the month first, and one partition for each month, so that a month is replaced as a whole.
BY_MONTH = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="month"))
_MONTH: Column = ("month", DateType(), "First day of the month")

BRONZE_SCHEMA = _schema([_MONTH, *((c, StringType(), "As delivered") for c in source.COLUMNS), *_META])
AIRLINES_SCHEMA = _schema([("airline", StringType(), "Code"), ("airline_name", StringType(), "Name"), *_META[1:]])
AIRPORTS_SCHEMA = _schema([*((c, StringType(), "As delivered") for c in source.AIRPORT_COLUMNS), *_META[1:]])
_CAUSES = "Filled only for flights that arrived 15 minutes late or more"
SILVER_SCHEMA = _schema(
    [
        _MONTH,
        ("flight_date", DateType(), "Day of the planned departure"),
        ("airline_code", StringType(), "Airline that flew, such as DL"),
        ("flight_number", IntegerType(), "Number of the flight"),
        ("tail_number", StringType(), "Registration of the aircraft"),
        *(
            (f"{end}_{what}", StringType(), f"{end.capitalize()}: {what.replace('_', ' ')}")
            for end in ("origin", "destination")
            for what in ("code", "city", "state", "state_name")
        ),
        ("scheduled_departure", TimestampType(), "Planned departure, local time of the airport"),
        ("departure_delay_min", DoubleType(), "Minutes late. Below 0: early"),
        ("arrival_delay_min", DoubleType(), "Minutes late. Below 0: early"),
        ("taxi_out_min", DoubleType(), "Minutes from the gate into the air"),
        ("taxi_in_min", DoubleType(), "Minutes from landing to the gate"),
        ("air_time_min", DoubleType(), "Minutes in the air"),
        ("is_cancelled", BooleanType(), "It did not fly"),
        ("is_diverted", BooleanType(), "It landed somewhere else"),
        ("cancellation_reason", StringType(), "airline, weather, air traffic or security"),
        ("distance_miles", DoubleType(), "Distance between the airports"),
        *(
            (f"{c}_delay_min", DoubleType(), f"Minutes late because of: {c.replace('_', ' ')}. {_CAUSES}")
            for c in ("carrier", "weather", "nas", "security", "late_aircraft")
        ),
        *_META,
    ]
)
REJECTS_SCHEMA = _schema(
    [
        _MONTH,
        ("flight_date", StringType(), "Day as delivered"),
        ("airline_code", StringType(), "Airline as delivered"),
        ("route", StringType(), "Airports as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_AIRLINE: Column = ("airline_code", StringType(), "Airline that flew, such as DL. Joins to dim_airline")
_ORIGIN: Column = ("origin_code", StringType(), "Airport of departure, such as ATL. Joins to dim_airport.airport_code")
_DESTINATION: Column = (
    "destination_code",
    StringType(),
    "Airport of arrival, such as LAX. Joins to dim_airport.airport_code",
)
_SEEN: list[Column] = [
    ("first_flight_on", DateType(), "First day with a flight in this data"),
    ("last_flight_on", DateType(), "Last day with a flight in this data"),
]
_WHY: list[Column] = [
    ("airline_delay_min", DoubleType(), "Minutes late because of the airline: crew, repairs, cleaning, loading"),
    ("weather_delay_min", DoubleType(), "Minutes late because of extreme weather"),
    (
        "air_traffic_delay_min",
        DoubleType(),
        "Minutes late because of traffic control or full airports",
    ),
    ("security_delay_min", DoubleType(), "Minutes late because of security"),
    ("late_aircraft_delay_min", DoubleType(), "Minutes late because the aircraft came late from the flight before"),
]
_FIGURES: list[Column] = [
    ("flights", LongType(), "Planned flights, also those that were cancelled"),
    ("on_time", LongType(), "Flights that arrived less than 15 minutes late"),
    ("cancelled", LongType(), "Flights that did not fly"),
    ("diverted", LongType(), "Flights that landed somewhere else"),
    ("on_time_pct", DoubleType(), "on_time as % of flights. Cancelled and diverted flights are not on time. For "
     "several rows together, divide the sums: do not average this"),
    ("cancelled_pct", DoubleType(), "cancelled as % of flights. For several rows together, divide the sums"),
    ("avg_departure_delay_min", DoubleType(), "Average minutes late at departure. Early flights count below 0"),
    ("avg_arrival_delay_min", DoubleType(), "Average minutes late at arrival. Early flights count below 0"),
    *((name, kind, f"{doc}, all late flights together") for name, kind, doc in _WHY),
]  # fmt: skip
_NOTE = (
    "Only flights inside the USA and its territories, of airlines with at least 0.5% of the revenue there. On time "
    "means less than 15 minutes late at arrival"
)
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_AIRPORT: (
        _schema(
            [
                ("airport_code", StringType(), "Code of three letters, such as ATL"),
                (
                    "current_code",
                    StringType(),
                    "The code that the airport has now, when it was renamed: DJT for PBI. Group by it over years",
                ),
                ("airport_name", StringType(), "Name"),
                ("city", StringType(), "City, or cities that it serves"),
                ("state_code", StringType(), "State or territory, such as GA. TT is the US Pacific"),
                ("state_name", StringType(), "Name of the state or territory"),
                ("country_code", StringType(), "USA, or the ISO code of a territory such as PRI"),
                ("latitude", DoubleType(), "Degrees north"),
                ("longitude", DoubleType(), "Degrees east"),
                ("elevation_m", DoubleType(), "Metres above the sea"),
                *_SEEN,
            ],
            key=1,
        ),
        f"Airports with city, state and coordinates. Join on airport_code. {CREDIT}; coordinates: OurAirports",
    ),
    DIM_AIRLINE: (
        _schema(
            [
                ("airline_code", StringType(), "Code, such as DL"),
                (
                    "airline_name",
                    StringType(),
                    "Name. Regional airlines fly for the large ones: SkyWest for Delta, United",
                ),
                *_SEEN,
            ],
            key=1,
        ),
        f"Airlines that report their flights. Join on airline_code. {CREDIT}",
    ),
    FLIGHT: (
        _schema(
            [
                _MONTH,
                ("flight_date", DateType(), "Day of the planned departure"),
                _AIRLINE,
                ("flight_number", IntegerType(), "Number of the flight"),
                _ORIGIN,
                _DESTINATION,
                ("scheduled_departure", TimestampType(), "Planned departure, local time of the airport"),
                ("departure_hour", IntegerType(), "Hour of the planned departure, 0 to 23, local time"),
                ("tail_number", StringType(), "Registration of the aircraft"),
                ("is_cancelled", BooleanType(), "It did not fly"),
                ("cancellation_reason", StringType(), "airline, weather, air traffic or security"),
                ("is_diverted", BooleanType(), "It landed somewhere else"),
                ("is_on_time", BooleanType(), "It arrived less than 15 minutes late"),
                ("departure_delay_min", DoubleType(), "Minutes late at departure. Below 0: early"),
                ("arrival_delay_min", DoubleType(), "Minutes late at arrival. Below 0: early. Empty when cancelled"),
                ("air_time_min", DoubleType(), "Minutes in the air"),
                ("taxi_out_min", DoubleType(), "Minutes from the gate into the air"),
                ("taxi_in_min", DoubleType(), "Minutes from landing to the gate"),
                ("distance_km", DoubleType(), "Distance between the airports"),
                *((name, kind, f"{doc}. {_CAUSES}") for name, kind, doc in _WHY),
                _META[0],
            ]
        ),
        f"Every flight, one row each: when, where, how late and why. {_NOTE}. {CREDIT}",
    ),
    DAY: (
        _schema([("flight_date", DateType(), "Day of the planned departure"), *_FIGURES], key=1),
        f"Flights, delays and cancellations of each day. {_NOTE}. {CREDIT}",
    ),
    MONTH: (
        _schema([_MONTH, *_FIGURES], key=1),
        f"Flights, delays and cancellations of each month. {_NOTE}. {CREDIT}",
    ),
    AIRLINE_MONTH: (
        _schema([_AIRLINE, _MONTH, *_FIGURES], key=2),
        f"Flights, delays and cancellations by airline and month. {_NOTE}. {CREDIT}",
    ),
    AIRPORT_MONTH: (
        _schema(
            [("airport_code", StringType(), "Airport of departure. Joins to dim_airport"), _MONTH, *_FIGURES], key=2
        ),
        f"Flights that left each airport, by month: how many, how late, how many cancelled. {_NOTE}. {CREDIT}",
    ),
    ROUTE_MONTH: (
        _schema([_ORIGIN, _DESTINATION, _AIRLINE, _MONTH, *_FIGURES], key=4),
        f"Flights, delays and cancellations by route, airline and month. {_NOTE}. {CREDIT}",
    ),
}


# ---------------------------------------------------------------------------------------------- months
def _month(text: str) -> dt.date:
    try:
        return dt.datetime.strptime(text, "%Y-%m").replace(tzinfo=dt.UTC).date()
    except ValueError as e:
        raise ValueError(f"end_month must look like 2026-10, not {text!r}") from e


def before(month: dt.date, n: int = 1) -> dt.date:
    index = month.year * 12 + month.month - 1 - n
    return dt.date(index // 12, index % 12 + 1, 1)


def check_params(p: dict[str, Any]) -> None:
    if not 1 <= int(p["months"]) <= MOST_MONTHS:
        raise ValueError(f"months must be from 1 to {MOST_MONTHS}")
    if p["end_month"] and not FIRST_MONTH <= _month(p["end_month"]) <= dt.datetime.now(dt.UTC).date():
        raise ValueError(f"end_month must be from {FIRST_MONTH:%Y-%m} to this month")


def _editions(ctx: StepContext, table: str) -> dict[dt.date, str]:
    return {
        r["month"]: r["edition"]
        for r in ctx.sql(f"SELECT month, any_value(edition) AS edition FROM {_t(table)} GROUP BY 1").to_pylist()  # noqa: S608
    }


def _changed(ctx: StepContext, theirs: str, ours: str) -> list[dt.date]:
    """The months whose edition in ``theirs`` is not the one in ``ours``."""
    have = _editions(ctx, ours)
    return sorted(m for m, edition in _editions(ctx, theirs).items() if have.get(m) != edition)


def _store(ctx: StepContext, tbl: Any, data: pa.Table, month: dt.date) -> None:
    tbl.overwrite(
        conform(data, tbl),
        overwrite_filter=EqualTo("month", month.isoformat()),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_flights", {"comment": f"Bronze: flights as delivered. {CREDIT}"})
    comment = {"comment": f"As delivered. {CREDIT}"}
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, BY_MONTH, properties=comment)
    airlines = ensure_table(ctx.catalog, AIRLINES_RAW, AIRLINES_SCHEMA, properties=comment)
    airports = ensure_table(
        ctx.catalog, AIRPORTS_RAW, AIRPORTS_SCHEMA, properties={"comment": "As delivered. Source: OurAirports"}
    )
    settings = get_settings()
    url, known = settings.flights_url.rstrip("/"), _editions(ctx, BRONZE)
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))

    def stamped(rows: pa.Table, **columns: Any) -> pa.Table:
        for name, value in {**columns, "_batch_id": ctx.run_id, "_ingested_at": now}.items():
            rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
        return rows

    wanted, given = int(ctx.params["months"]), ctx.params["end_month"]
    month = _month(given) if given else dt.datetime.now(dt.UTC).date().replace(day=1)
    loaded = published = 0
    with source.client(transport) as http:
        # Both lists come first: when one fails, nothing has been downloaded in vain.
        lists = [(AIRPORTS_RAW, airports, source.airports(http, settings.airports_url.rstrip("/"), wait_s))]
        try:
            lists.append((AIRLINES_RAW, airlines, source.airlines(http, url, wait_s)))
        except source.SourceError as e:
            # The names seldom change. Flights are worth more than the newest list, so the last one stays.
            ctx.quality(
                AIRLINES_RAW, "the site has the names of airlines", False, str(e)[:200], "a list", warn_only=True
            )
            if airlines.current_snapshot() is None:
                lists.append((AIRLINES_RAW, airlines, source.known_airlines()))
        for ident, part, rows in lists:
            if not ctx.quality(ident, "the list has rows", rows.num_rows > 0, rows.num_rows, "> 0"):
                raise DataQualityError(f"{ident} would be empty")
            part.overwrite(conform(stamped(rows), part), snapshot_properties={"olh.run_id": ctx.run_id})
        waited = 0
        while published < wanted and month >= FIRST_MONTH:
            found = source.month(http, url, month, known.get(month), wait_s)
            if found is None:
                waited += 1
                if published or given or waited > LATEST_AFTER:
                    raise source.SourceError(f"the BTS has no flights of {month:%B %Y}")
            else:
                published += 1
            if isinstance(found, source.Edition):
                n = found.rows.num_rows
                if not ctx.quality(BRONZE, f"{month:%Y-%m} has flights", n > 0, n, "> 0"):
                    raise DataQualityError(f"the file of {month:%B %Y} has no flights")
                # Each month is stored at once, so that a run that is stopped goes on from there.
                _store(ctx, tbl, stamped(found.rows, month=month, edition=found.mark), month)
                loaded += n
                ctx.log(f"{month:%B %Y}: {n} flights")
            month = before(month)
    ctx.lineage([SOURCE, AIRPORT_SOURCE], [BRONZE, AIRLINES_RAW, AIRPORTS_RAW])
    message = f"{loaded} flights" if loaded else "these months are loaded already"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_flights", {"comment": f"Silver: checked flights. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog, SILVER, SILVER_SCHEMA, BY_MONTH, properties={"comment": f"Checked flights. {CREDIT}"}
    )
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, BY_MONTH, properties={"comment": "Rows that were set aside"}
    )
    good = bad = 0
    for month in _changed(ctx, BRONZE, SILVER):
        con = duckdb.connect()
        day = f"DATE '{month}'"
        con.register("batch", ctx.sql(f"SELECT * FROM {_t(BRONZE)} WHERE month = {day}"))  # noqa: S608
        con.execute(f"CREATE TABLE sorted AS {sql.SILVER_SQL.replace('$month', day)}")
        ((n, aside),) = con.execute("SELECT count(*), count(reason) FROM sorted").fetchall()
        name = f"{month:%Y-%m}: less than 1% of the flights set aside"
        if not ctx.quality(SILVER, name, aside < 0.01 * n, aside, f"of {n}"):
            raise DataQualityError(f"{aside} of {n} flights of {month:%B %Y} broke a rule")
        out = con.sql(
            f"SELECT {day} AS month, raw_date AS flight_date, airline_code, raw_route AS route, reason, edition, "  # noqa: S608
            "_batch_id, _ingested_at FROM sorted WHERE reason IS NOT NULL ORDER BY 2, 3, 4"
        ).to_arrow_table()
        if out.num_rows:
            ctx.log(f"Set {aside} flights of {month:%B %Y} aside in {REJECTS}", "WARN")
        _store(ctx, rejects, out, month)
        rows = con.sql(
            f"SELECT {day} AS month, * FROM sorted WHERE reason IS NULL "  # noqa: S608
            "ORDER BY flight_date, airline_code, flight_number, origin_code"
        ).to_arrow_table()
        _store(ctx, tbl, rows, month)
        good, bad = good + rows.num_rows, bad + aside
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=good + bad, rows_out=good, message=f"{good} flights, {bad} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_flights", {"comment": f"Gold: how punctual US flights are. {CREDIT}"})
    schema, comment = GOLD[FLIGHT]
    flight = ensure_table(ctx.catalog, FLIGHT, schema, BY_MONTH, properties={"comment": comment})
    months = _changed(ctx, SILVER, FLIGHT)
    places = {"flights": _t(SILVER), "airlines": _t(AIRLINES_RAW), "airports": _t(AIRPORTS_RAW)}
    airports = ctx.sql(sql.DIM_AIRPORT_SQL.format_map(places))
    airlines = ctx.sql(sql.DIM_AIRLINE_SQL.format_map(places))
    validate(ctx, DIM_AIRPORT, AIRPORT_CONTRACT, airports)
    located = airports.num_rows - airports["latitude"].null_count
    if not ctx.quality(
        DIM_AIRPORT,
        "airports have coordinates",
        located >= 0.95 * airports.num_rows,
        located,
        f"of {airports.num_rows}",
    ):
        raise DataQualityError(f"only {located} of {airports.num_rows} airports are in the list of OurAirports")

    # Every month is checked before the first one is stored: a run that fails leaves Gold as it was.
    # It is read again then, because ten months of flights do not fit into the memory of a small machine.
    def flights(month: dt.date) -> pa.Table:
        return ctx.sql(sql.FLIGHT_SQL.format_map(places).replace("$month", f"DATE '{month}'"))

    for month in months:
        rows = flights(month)
        con = duckdb.connect()
        con.register("late", rows)
        ((late, explained),) = con.execute(sql.CHECKS_SQL).fetchall()
        name = f"{month:%Y-%m}: the causes of a delay add up to the delay"
        # Before June 2003 the airlines did not report causes.
        fine = explained >= 0.99 * late or month < dt.date(2003, 6, 1)
        if not ctx.quality(FLIGHT, name, fine, f"{late - explained} of {late} differ", "at most 1%"):
            raise DataQualityError(f"the delays of {month:%B %Y} do not fit their causes")
        validate(ctx, FLIGHT, FLIGHT_CONTRACT, rows)
    # The dimensions go first, so that no flight is without its airport.
    for ident, data in ((DIM_AIRPORT, airports), (DIM_AIRLINE, airlines)):
        _replace(ctx, ident, data)
    for month in months:
        _store(ctx, flight, flights(month), month)
    total = ctx.sql(f"SELECT count(*) AS n FROM {_t(FLIGHT)}").to_pylist()[0]["n"]
    counted = {ident: ctx.sql(query.format(fct_flight=_t(FLIGHT))) for ident, query in FACTS.items()}
    for ident, data in counted.items():
        n = sum(data["flights"].to_pylist())
        if not ctx.quality(ident, "has every flight once", n == total, n, str(total)):
            raise DataQualityError(f"{ident} counts {n} flights instead of {total}")
        validate(ctx, ident, FACT_CONTRACT, data)
    for ident, data in counted.items():
        _replace(ctx, ident, data)
    ctx.lineage([SILVER, AIRLINES_RAW, AIRPORTS_RAW], list(GOLD))
    return StepOutcome(
        rows_in=total,
        rows_out=total,
        snapshot_id=ctx.catalog.load_table(FLIGHT).current_snapshot().snapshot_id,
        message=f"{total} flights of {airlines.num_rows} airlines between {airports.num_rows} airports, "
        f"{len(months)} months are new",
    )


def _replace(ctx: StepContext, ident: str, data: pa.Table) -> None:
    schema, comment = GOLD[ident]
    tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})


pipeline = Pipeline(
    name="flights_medallion",
    title="US flights: Bronze → Silver → Gold",
    description="Loads every flight inside the USA of the large airlines, half a million a month, with delays, their "
    "causes and cancellations, from the US Bureau of Transportation Statistics. Builds a location dimension of "
    "airports, airlines, one row for each flight, and figures by day, airline, airport and route in Gold.",
    domain="flights",
    example="Which airline was late the most often last month?",
    refresh=Refresh("30 9 * * 3", params={"months": 3}),
    headlines=(Headline("US flights on time", MONTH, "on_time_pct", "month"),),
    joins=(
        Join(FLIGHT, DIM_AIRLINE, "airline_code"),
        Join(AIRLINE_MONTH, DIM_AIRLINE, "airline_code"),
        Join(ROUTE_MONTH, DIM_AIRLINE, "airline_code"),
        Join(AIRPORT_MONTH, DIM_AIRPORT, "airport_code"),
        Join(DIM_AIRPORT, "gld_us_banks.dim_state", "state_code"),
        Join(DIM_AIRPORT, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "flight",
        "flights",
        "airline",
        "airlines",
        "airport",
        "airports",
        "flight delays",
        "delayed flights",
        "cancelled flights",
        "punctual",
        "on time",
        "air travel",
    ),
    params=[
        Param("months", "integer", 13, f"How many months to load, 1 to {MOST_MONTHS}. Each is a file of 30 MB"),
        Param("end_month", "string", None, "Last month to load, such as 2026-10. Empty: the newest one"),
    ],
    steps=[
        Step(
            "ingest",
            "Download the months that are new or changed",
            ingest,
            [SOURCE, AIRPORT_SOURCE],
            [BRONZE, AIRLINES_RAW, AIRPORTS_RAW],
        ),
        Step("refine", "Check each flight, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build airports, airlines, flights and their figures",
            build_gold,
            [SILVER, AIRLINES_RAW, AIRPORTS_RAW],
            list(GOLD),
        ),
    ],
    validate=check_params,
)
