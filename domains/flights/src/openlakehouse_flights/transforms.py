"""The SQL of the flights pipeline. ``{raw}``, ``{flights}`` and the like are table names; ``$month`` is replaced by the
steps, because the engine that reads the lakehouse takes no parameters."""

from __future__ import annotations

# hhmm as minutes after midnight. 2400 is the midnight after the day.
_MINUTES = "(left(lpad({0}, 4, '0'), 2)::INT * 60 + right({0}, 2)::INT)"
_CAUSES = ("carrier", "weather", "nas", "security", "late_aircraft")

SILVER_SQL = f"""
WITH typed AS (
    SELECT try_cast(flight_date AS DATE) AS flight_date, airline AS airline_code,
           try_cast(flight_number AS INTEGER) AS flight_number, tail_number,
           origin AS origin_code, origin_city, origin_state, origin_state_name,
           dest AS destination_code, dest_city AS destination_city, dest_state AS destination_state,
           dest_state_name AS destination_state_name,
           CASE WHEN regexp_full_match(scheduled_departure, '[0-9]{{1,4}}')
                THEN {_MINUTES.format("scheduled_departure")} END AS departure_minute,
           try_cast(departure_delay AS DOUBLE) AS departure_delay_min,
           try_cast(arrival_delay AS DOUBLE) AS arrival_delay_min,
           try_cast(taxi_out AS DOUBLE) AS taxi_out_min, try_cast(taxi_in AS DOUBLE) AS taxi_in_min,
           try_cast(air_time AS DOUBLE) AS air_time_min,
           try_cast(cancelled AS DOUBLE) = 1 AS is_cancelled, try_cast(diverted AS DOUBLE) = 1 AS is_diverted,
           CASE cancellation_code WHEN 'A' THEN 'airline' WHEN 'B' THEN 'weather' WHEN 'C' THEN 'air traffic'
                WHEN 'D' THEN 'security' END AS cancellation_reason,
           try_cast(distance_miles AS DOUBLE) AS distance_miles,
           {", ".join(f"try_cast({c}_delay AS DOUBLE) AS {c}_delay_min" for c in _CAUSES)},
           flight_date AS raw_date, origin || '-' || dest AS raw_route, edition, _batch_id, _ingested_at,
           cancellation_code
    FROM batch
), numbered AS (
    SELECT *, row_number() OVER (PARTITION BY flight_date, airline_code, flight_number, origin_code, destination_code,
                                 departure_minute) AS copy
    FROM typed
)
SELECT * EXCLUDE (departure_minute, copy),
       flight_date::TIMESTAMP + to_minutes(departure_minute) AS scheduled_departure,
       CASE
           WHEN flight_date IS NULL OR date_trunc('month', flight_date) <> $month THEN 'not in this month'
           WHEN airline_code IS NULL OR flight_number IS NULL THEN 'no airline or number'
           WHEN NOT coalesce(regexp_full_match(origin_code, '[A-Z0-9]{{3}}')
                    AND regexp_full_match(destination_code, '[A-Z0-9]{{3}}'), false) THEN 'no airport'
           WHEN coalesce(departure_minute, 9999) > 1440 THEN 'unreadable time'
           WHEN is_cancelled IS NULL OR is_diverted IS NULL THEN 'unknown whether it flew'
           WHEN NOT is_cancelled AND NOT is_diverted AND arrival_delay_min IS NULL THEN 'no arrival'
           WHEN is_cancelled AND cancellation_code IS NOT NULL AND cancellation_reason IS NULL THEN 'unknown reason'
           WHEN coalesce(distance_miles, 0) <= 0 THEN 'no distance'
           WHEN copy > 1 THEN 'there twice'
       END AS reason
FROM numbered
"""

FLIGHT_SQL = """
SELECT date_trunc('month', flight_date)::DATE AS month, flight_date, airline_code, flight_number, origin_code,
       destination_code, scheduled_departure, hour(scheduled_departure)::INT AS departure_hour, tail_number,
       is_cancelled, cancellation_reason, is_diverted,
       NOT is_cancelled AND NOT is_diverted AND arrival_delay_min < 15 AS is_on_time,
       departure_delay_min, arrival_delay_min, air_time_min, taxi_out_min, taxi_in_min,
       round(distance_miles * 1.609344, 0) AS distance_km,
       carrier_delay_min AS airline_delay_min, weather_delay_min, nas_delay_min AS air_traffic_delay_min,
       security_delay_min, late_aircraft_delay_min, edition
FROM {flights} WHERE month = $month
"""

# The same figures for every fact, so that a share means the same everywhere.
FIGURES = """
       count(*) AS flights, count(*) FILTER (is_on_time) AS on_time, count(*) FILTER (is_cancelled) AS cancelled,
       count(*) FILTER (is_diverted) AS diverted,
       round(100.0 * count(*) FILTER (is_on_time) / count(*), 2) AS on_time_pct,
       round(100.0 * count(*) FILTER (is_cancelled) / count(*), 2) AS cancelled_pct,
       round(avg(departure_delay_min), 2) AS avg_departure_delay_min,
       round(avg(arrival_delay_min), 2) AS avg_arrival_delay_min,
       coalesce(sum(airline_delay_min), 0) AS airline_delay_min,
       coalesce(sum(weather_delay_min), 0) AS weather_delay_min,
       coalesce(sum(air_traffic_delay_min), 0) AS air_traffic_delay_min,
       coalesce(sum(security_delay_min), 0) AS security_delay_min,
       coalesce(sum(late_aircraft_delay_min), 0) AS late_aircraft_delay_min
"""

DIM_AIRPORT_SQL = """
WITH seen AS (
    SELECT origin_code AS airport_code, origin_city AS city, origin_state AS state_code,
           origin_state_name AS state_name, flight_date FROM {flights}
    UNION ALL
    SELECT destination_code, destination_city, destination_state, destination_state_name, flight_date FROM {flights}
), latest AS (
    SELECT airport_code, arg_max(city, flight_date) AS city, arg_max(state_code, flight_date) AS state_code,
           arg_max(state_name, flight_date) AS state_name,
           min(flight_date) AS first_flight_on, max(flight_date) AS last_flight_on
    FROM seen GROUP BY 1
), known AS (
    SELECT iata_code, arg_min(struct_pack(airport_name, latitude, longitude, elevation_ft, country, kind),
                              kind = 'closed') AS a
    FROM {airports} GROUP BY 1
), renamed AS (  -- a code that the airport no longer has is among its keywords: PBI became DJT in 2026
    SELECT airport_code, min(iata_code) AS current_code
    FROM latest JOIN {airports}
      ON list_contains(string_split(replace(keywords, ' ', ''), ','), airport_code) AND contains(city, municipality)
    WHERE airport_code NOT IN (SELECT iata_code FROM known) GROUP BY 1
)
SELECT l.airport_code, coalesce(r.current_code, l.airport_code) AS current_code,
       coalesce(a.airport_name, l.city) AS airport_name,
       trim(regexp_replace(l.city, ',[^,]*$', '')) AS city, l.state_code, l.state_name,
       CASE coalesce(a.country, 'US') WHEN 'US' THEN 'USA' WHEN 'PR' THEN 'PRI' WHEN 'VI' THEN 'VIR'
            WHEN 'GU' THEN 'GUM' WHEN 'AS' THEN 'ASM' WHEN 'MP' THEN 'MNP' END AS country_code,
       try_cast(a.latitude AS DOUBLE) AS latitude, try_cast(a.longitude AS DOUBLE) AS longitude,
       round(try_cast(a.elevation_ft AS DOUBLE) * 0.3048) AS elevation_m, l.first_flight_on, l.last_flight_on
FROM latest l LEFT JOIN renamed r USING (airport_code)
LEFT JOIN known ON iata_code = coalesce(r.current_code, l.airport_code) ORDER BY 1
"""

DIM_AIRLINE_SQL = """
SELECT f.airline_code, coalesce(any_value(n.airline_name), f.airline_code) AS airline_name,
       min(f.flight_date) AS first_flight_on, max(f.flight_date) AS last_flight_on
FROM {flights} f LEFT JOIN {airlines} n ON n.airline = f.airline_code GROUP BY 1 ORDER BY 1
"""


def fact(keys: dict[str, str], table: str = "{fct_flight}") -> str:
    """Flights counted by some columns of a flight."""
    named = ", ".join(f"{sql} AS {name}" if sql != name else name for name, sql in keys.items())
    return f"SELECT {named}, {FIGURES} FROM {table} GROUP BY {', '.join(keys.values())} ORDER BY {', '.join(keys)}"  # noqa: S608


FACTS = {
    "fct_day": fact({"flight_date": "flight_date"}),
    "fct_month": fact({"month": "month"}),
    "fct_airline_month": fact({"airline_code": "airline_code", "month": "month"}),
    "fct_airport_month": fact({"airport_code": "origin_code", "month": "month"}),
    "fct_route_month": fact(
        {
            "origin_code": "origin_code",
            "destination_code": "destination_code",
            "airline_code": "airline_code",
            "month": "month",
        }
    ),
}

# The BTS splits the delay of every flight that is 15 minutes late or more into its causes.
CHECKS_SQL = """
SELECT count(*) AS late,
       count(*) FILTER (abs(airline_delay_min + weather_delay_min + air_traffic_delay_min + security_delay_min
                            + late_aircraft_delay_min - arrival_delay_min) <= 0.5) AS explained
FROM late WHERE arrival_delay_min >= 15
"""
