"""SQL of the pipeline. ``raw`` is one file of storms or one year of earthquakes as text."""

from __future__ import annotations

# What people call it -> the names of the National Weather Service
KINDS: dict[str, tuple[str, ...]] = {
    "Tornado": ("Tornado",),
    "Hurricane": (
        "Hurricane (Typhoon)",
        "Hurricane",
        "Tropical Storm",
        "Tropical Depression",
        "Storm Surge/Tide",
        "Marine Hurricane/Typhoon",
        "Marine Tropical Storm",
        "Marine Tropical Depression",
    ),
    "Flood": ("Flood", "Flash Flood", "Heavy Rain", "Coastal Flood", "Lakeshore Flood", "Debris Flow"),
    "Hail": ("Hail", "Marine Hail"),
    "Wind": (
        "Thunderstorm Wind",
        "High Wind",
        "Strong Wind",
        "Marine Thunderstorm Wind",
        "Marine High Wind",
        "Marine Strong Wind",
        "Dust Storm",
        "Dust Devil",
    ),
    "Winter storm": (
        "Winter Storm",
        "Winter Weather",
        "Heavy Snow",
        "Blizzard",
        "Ice Storm",
        "Lake-Effect Snow",
        "Sleet",
        "Avalanche",
    ),
    "Cold": ("Cold/Wind Chill", "Extreme Cold/Wind Chill", "Frost/Freeze"),
    "Heat": ("Heat", "Excessive Heat"),
    "Drought": ("Drought",),
    "Wildfire": ("Wildfire", "Dense Smoke"),
    "Lightning": ("Lightning", "Marine Lightning"),
    "Surf": ("High Surf", "Rip Current", "Sneakerwave", "Seiche", "Tsunami", "Astronomical Low Tide"),
}


def _usd(column: str) -> str:
    """``1.5M`` -> 1500000. Zero is empty too: offices enter it when there was no damage and when nobody estimated it,
    as for the fires in Los Angeles in 2025. H is hundreds."""
    return (
        f"nullif(try_cast(regexp_extract({column}, '^([0-9.]+)', 1) AS DOUBLE) * CASE upper(right({column}, 1)) "
        "WHEN 'H' THEN 1e2 WHEN 'K' THEN 1e3 WHEN 'M' THEN 1e6 WHEN 'B' THEN 1e9 WHEN 'T' THEN 1e12 ELSE 1 END, 0)"
    )


def _time(column: str) -> str:
    return f"strptime({column}, '%d-%b-%y %H:%M:%S')"


# Counties have numbers that all agencies use. Forecast zones do not, and in Alaska and the territories the numbers of
# counties are often those of zones, so there the state is all that is known.
STORMS_SQL = f"""
SELECT r.EVENT_ID::BIGINT AS storm_id,
       r.EPISODE_ID::BIGINT AS episode_id,
       $year AS year,
       s.place_code AS state_code,
       CASE WHEN r.CZ_TYPE = 'C' AND r.STATE_FIPS::INT < 60 AND s.place_code NOT IN ('AK', 'HI')
            THEN lpad(r.STATE_FIPS, 2, '0') || lpad(r.CZ_FIPS, 3, '0') ELSE s.place_code END AS place_code,
       r.CZ_NAME AS area,
       coalesce(k.kind, 'Other') AS kind,
       r.EVENT_TYPE AS event_type,
       {_time("r.BEGIN_DATE_TIME")} AS began_at,
       {_time("r.END_DATE_TIME")} AS ended_at,
       r.CZ_TIMEZONE AS timezone,
       coalesce(r.DEATHS_DIRECT::INT, 0) AS deaths,
       coalesce(r.DEATHS_INDIRECT::INT, 0) AS indirect_deaths,
       coalesce(r.INJURIES_DIRECT::INT, 0) AS injuries,
       {_usd("r.DAMAGE_PROPERTY")} AS property_damage_usd,
       {_usd("r.DAMAGE_CROPS")} AS crop_damage_usd,
       CASE WHEN r.EVENT_TYPE LIKE '%Hail' THEN try_cast(r.MAGNITUDE AS DOUBLE) END AS hail_inches,
       CASE WHEN r.EVENT_TYPE LIKE '%Wind' THEN round(nullif(try_cast(r.MAGNITUDE AS DOUBLE), 0) * 1.15078) END
           AS wind_mph,
       try_cast(regexp_extract(r.TOR_F_SCALE, '([0-5])$', 1) AS INT) AS tornado_scale,
       CASE WHEN abs(try_cast(r.BEGIN_LAT AS DOUBLE)) <= 75 THEN try_cast(r.BEGIN_LAT AS DOUBLE) END AS latitude,
       CASE WHEN abs(try_cast(r.BEGIN_LAT AS DOUBLE)) <= 75 THEN try_cast(r.BEGIN_LON AS DOUBLE) END AS longitude
FROM raw r
JOIN states s ON s.number = r.STATE_FIPS
LEFT JOIN kinds k ON k.event_type = r.EVENT_TYPE
QUALIFY row_number() OVER (PARTITION BY r.EVENT_ID ORDER BY r.END_DATE_TIME) = 1
"""
QUAKES_SQL = """
SELECT r.id AS earthquake_id,
       $year AS year,
       (r.time::TIMESTAMPTZ) AS happened_at,
       round(r.mag::DOUBLE, 1) AS magnitude,
       r.magType AS magnitude_type,
       round(r.depth::DOUBLE, 1) AS depth_km,
       r.latitude::DOUBLE AS latitude,
       r.longitude::DOUBLE AS longitude,
       r.place,
       p.place_code,
       r.status = 'reviewed' AS is_reviewed
FROM raw r
JOIN found p ON p.place = r.place
WHERE r.type = 'earthquake' AND r.mag::DOUBLE >= 4.45  -- some were found to be weaker later
QUALIFY row_number() OVER (PARTITION BY r.id ORDER BY r.updated DESC) = 1
"""
# The name that NOAA uses most often: single storms have the number of one county and the name of another.
COUNTIES_SQL = """
SELECT place_code, state_code, mode(area) AS area, round(median(latitude), 3) AS latitude,
       round(median(longitude), 3) AS longitude
FROM {storms} WHERE length(place_code) = 5 GROUP BY ALL
"""
STORM_MONTH_SQL = """
SELECT place_code, last_day(began_at::DATE) AS month_end, kind, state_code,
       count(*)::BIGINT AS storms,
       sum(deaths)::BIGINT AS deaths,
       sum(indirect_deaths)::BIGINT AS indirect_deaths,
       sum(injuries)::BIGINT AS injuries,
       round(sum(property_damage_usd)) AS property_damage_usd,
       round(sum(crop_damage_usd)) AS crop_damage_usd,
       CASE WHEN count(property_damage_usd) + count(crop_damage_usd) > 0
            THEN round(sum(coalesce(property_damage_usd, 0) + coalesce(crop_damage_usd, 0))) END AS damage_usd,
       max(tornado_scale)::INT AS strongest_tornado,
       max(hail_inches) AS largest_hail_inches,
       max(wind_mph) AS strongest_wind_mph
FROM {storms} GROUP BY ALL
"""
SEVERE_USD = 1_000_000
SEVERE_SQL = f"""
SELECT storm_id, episode_id, began_at::DATE AS day, state_code, place_code, area, kind, event_type,
       deaths, indirect_deaths, injuries, property_damage_usd, crop_damage_usd,
       nullif(coalesce(property_damage_usd, 0) + coalesce(crop_damage_usd, 0), 0) AS damage_usd,
       tornado_scale, latitude, longitude
FROM {{storms}}
WHERE deaths + indirect_deaths > 0 OR coalesce(property_damage_usd, 0) + coalesce(crop_damage_usd, 0) >= {SEVERE_USD}
"""
QUAKE_SQL = """
SELECT earthquake_id, happened_at, (happened_at AT TIME ZONE 'UTC')::DATE AS day, place_code, magnitude, depth_km,
       latitude, longitude, place, is_reviewed
FROM {quakes}
"""
STRONG = 6
# Twelve months up to each month, because storms have seasons. A sum is empty until twelve whole months are there.
YEAR_SQL = f"""
WITH months AS (
    SELECT last_day(m::DATE) AS month_end
    FROM generate_series($first::TIMESTAMP, $last::TIMESTAMP, INTERVAL 1 MONTH) t(m)
), s AS (
    SELECT month_end, sum(deaths) AS deaths, sum(damage_usd::DECIMAL(38, 2)) AS damage,
           sum(storms) FILTER (kind = 'Tornado') AS tornadoes
    FROM storm_month GROUP BY 1
), q AS (
    SELECT last_day(day) AS month_end, count(*) FILTER (magnitude >= {STRONG}) AS strong FROM quake GROUP BY 1
), both_ AS (
    SELECT month_end, s.deaths, s.damage, coalesce(s.tornadoes, 0) AS tornadoes, coalesce(q.strong, 0) AS strong,
           month_end <= $storms_until AS has_storms
    FROM months LEFT JOIN s USING (month_end) LEFT JOIN q USING (month_end)
)
SELECT month_end,
       CASE WHEN has_storms AND count(*) OVER w = 12 THEN sum(deaths) OVER w END::BIGINT AS storm_deaths_12m,
       CASE WHEN has_storms AND count(*) OVER w = 12 THEN sum(damage) OVER w END::DOUBLE AS storm_damage_12m_usd,
       CASE WHEN has_storms AND count(*) OVER w = 12 THEN sum(tornadoes) OVER w END::BIGINT AS tornadoes_12m,
       CASE WHEN count(*) OVER w = 12 THEN sum(strong) OVER w END::BIGINT AS strong_earthquakes_12m
FROM both_ WINDOW w AS (ORDER BY month_end ROWS 11 PRECEDING) ORDER BY 1
"""
