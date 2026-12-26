"""The SQL of each layer (DuckDB)."""

from __future__ import annotations

# element: (Silver column, what one unit of the source is in it, lowest and highest believable value). NOAA delivers
# temperatures in tenths of a degree Celsius, rain in tenths of a millimetre and wind in tenths of a metre a second.
MEASURES: dict[str, tuple[str, float, float, float]] = {
    "tmax": ("tmax_c", 0.1, -70, 60),
    "tmin": ("tmin_c", 0.1, -70, 60),
    "prcp": ("precipitation_mm", 0.1, 0, 2000),
    "snow": ("snowfall_mm", 1, 0, 2500),
    "snwd": ("snow_depth_mm", 1, 0, 12000),
    "awnd": ("wind_avg_ms", 0.1, 0, 110),
}

# The newest delivery of each station and day. Rows without either are set aside by ROW_REJECTS_SQL.
ROWS_SQL = """
SELECT * FROM (
    SELECT *, row_number() OVER (PARTITION BY station, try_cast(date AS DATE) ORDER BY _ingested_at DESC) AS rn
    FROM batch
    WHERE regexp_full_match(coalesce(station, ''), 'US[WC][0-9]{8}') AND try_cast(date AS DATE) IS NOT NULL
) WHERE rn = 1"""

ROW_REJECTS_SQL = """
SELECT station AS location_id, date AS observed_on, NULL AS element, NULL AS value,
       CASE WHEN regexp_full_match(coalesce(station, ''), 'US[WC][0-9]{8}') THEN 'not a date'
            ELSE 'not a station of the US government' END AS reason, _batch_id, _ingested_at
FROM batch
WHERE NOT regexp_full_match(coalesce(station, ''), 'US[WC][0-9]{8}') OR try_cast(date AS DATE) IS NULL"""


def values_sql() -> str:
    """One row for each value, with the reason why it is set aside, if any. The second of the comma-separated attributes
    is NOAA's own quality flag: anything there means that the value failed a check of theirs."""
    parts = [
        f"""SELECT station AS location_id, CAST(date AS DATE) AS observed_on, '{element.upper()}' AS element,
                   trim({element}) AS value, round(try_cast(trim({element}) AS DOUBLE) * {unit}, 1) AS v,
                   trim(coalesce(split_part({element}_attributes, ',', 2), '')) AS flag, {low} AS low, {high} AS high,
                   _batch_id, _ingested_at
            FROM newest WHERE trim(coalesce({element}, '')) <> ''"""
        for element, (_, unit, low, high) in MEASURES.items()
    ]
    return f"""
WITH one AS ({" UNION ALL ".join(parts)}),
     pair AS (SELECT *, max(v) FILTER (element = 'TMAX' AND flag = '') OVER d AS warmest,
                     min(v) FILTER (element = 'TMIN' AND flag = '') OVER d AS coldest
              FROM one WINDOW d AS (PARTITION BY location_id, observed_on))
SELECT * EXCLUDE (low, high, warmest, coldest),
       CASE WHEN v IS NULL THEN 'not a number'
            WHEN flag <> '' THEN 'failed a quality check of NOAA (' || flag || ')'
            WHEN v < low OR v > high THEN 'not believable'
            WHEN element IN ('TMAX', 'TMIN') AND coldest > warmest THEN 'minimum above maximum'
       END AS reason
FROM pair"""


def silver_sql() -> str:
    columns = ",\n       ".join(
        f"max(v) FILTER (element = '{element.upper()}') AS {name}" for element, (name, *_) in MEASURES.items()
    )
    return f"""
SELECT location_id, observed_on, {columns}, any_value(_batch_id) AS _batch_id, max(_ingested_at) AS _ingested_at
FROM sorted WHERE reason IS NULL GROUP BY location_id, observed_on ORDER BY observed_on, location_id"""


# What the newest delivery says about each station.
STATIONS_SQL = """
SELECT station AS location_id, trim(name) AS name, try_cast(latitude AS DOUBLE) AS latitude,
       try_cast(longitude AS DOUBLE) AS longitude, try_cast(elevation AS DOUBLE) AS elevation_m,
       _batch_id, _ingested_at
FROM newest
WHERE name IS NOT NULL AND try_cast(latitude AS DOUBLE) IS NOT NULL AND try_cast(longitude AS DOUBLE) IS NOT NULL
QUALIFY row_number() OVER (PARTITION BY station ORDER BY CAST(date AS DATE) DESC, _ingested_at DESC) = 1
ORDER BY station"""

# NOAA's names end with the state and the country: "BOSTON LOGAN INTERNATIONAL AIRPORT, MA US".
LOCATION_SQL = """
WITH s AS (
    SELECT *, nullif(regexp_extract(name, ', ([A-Z]{{2}}) US$', 1), '') AS state_code,
           regexp_replace(name, ', [A-Z]{{2}} US$', '') AS short
    FROM {stations}
), days AS (
    SELECT location_id, min(observed_on) AS first_day, max(observed_on) AS last_day, count(*) AS days
    FROM {silver} GROUP BY location_id
)
SELECT s.location_id, s.short AS name, coalesce(c.city, s.short) AS city, s.state_code, st.state,
       st.region, st.division, 'United States' AS country, s.latitude, s.longitude, s.elevation_m,
       days.first_day, days.last_day, days.days
FROM s JOIN days USING (location_id) LEFT JOIN cities c USING (location_id) LEFT JOIN states st USING (state_code)
ORDER BY s.location_id"""

# Heating and cooling degree days use 18 °C, the usual base outside the US.
WEATHER_SQL = """
WITH d AS (SELECT *, round((tmax_c + tmin_c) / 2, 2) AS tmean_c FROM {silver})
SELECT location_id, observed_on, tmax_c, tmin_c, tmean_c, round(tmax_c - tmin_c, 1) AS temp_range_c,
       CASE WHEN count(tmean_c) OVER week = 7 THEN round(avg(tmean_c) OVER week, 2) END AS tmean_7d_c,
       greatest(18 - tmean_c, 0) AS heating_degree_days, greatest(tmean_c - 18, 0) AS cooling_degree_days,
       precipitation_mm, precipitation_mm >= 1 AS is_wet_day, snowfall_mm, snow_depth_mm, wind_avg_ms
FROM d
WINDOW week AS (PARTITION BY location_id ORDER BY observed_on
                RANGE BETWEEN INTERVAL 6 DAYS PRECEDING AND CURRENT ROW)
ORDER BY observed_on, location_id"""
