"""SQL of the planet pipeline (DuckDB)."""

from __future__ import annotations

FIRST, LAST = 1850, 1900  # The time before most of the warming, as in the reports of the UN climate panel

# One row for each measure, zone, part and month. Placeholders of the sources for "not known" become empty.
SILVER_SQL = """
WITH cells AS (
    SELECT series, part, zone, CASE WHEN series = 'temperature' THEN regexp_split_to_array(text, '\\s+')
        ELSE [trim(c) FOR c IN string_split(text, ',')] END AS c FROM raw
),
typed AS (
    SELECT 'temperature' AS measure, zone, part, try_cast(c[1] AS INT) AS year, try_cast(c[2] AS INT) AS month,
        try_cast(c[3] AS DOUBLE) AS value, NULL::DOUBLE AS trend FROM cells WHERE series = 'temperature'
    UNION ALL
    SELECT part, zone, 'air', try_cast(c[1] AS INT), try_cast(c[2] AS INT), try_cast(c[4] AS DOUBLE),
        try_cast(CASE WHEN zone = 'mauna_loa' THEN c[5] ELSE c[6] END AS DOUBLE) FROM cells WHERE series = 'gas'
    UNION ALL
    SELECT 'ice_extent', zone, 'sea', try_cast(c[1] AS INT), try_cast(c[2] AS INT), try_cast(c[5] AS DOUBLE), NULL
    FROM cells WHERE series = 'ice'
    UNION ALL
    SELECT 'ice_area', zone, 'sea', try_cast(c[1] AS INT), try_cast(c[2] AS INT), try_cast(c[6] AS DOUBLE), NULL
    FROM cells WHERE series = 'ice'
    UNION ALL
    -- Each line is a pass of about ten days, with one column for each satellite
    SELECT 'sea_level', zone, 'ocean', floor(day)::INT, (floor((day - floor(day)) * 12) + 1)::INT, avg(mm), NULL
    FROM (SELECT zone, try_cast(c[1] AS DOUBLE) AS day, unnest([try_cast(x AS DOUBLE) FOR x IN c[2:]]) AS mm
          FROM cells WHERE series = 'sea_level') WHERE mm IS NOT NULL GROUP BY ALL
)
SELECT measure, zone AS zone_code, part, make_date(year, month, 1) AS month, value,
    CASE WHEN trend > -99 THEN trend END AS trend
FROM typed WHERE value > -99 ORDER BY ALL"""

ZONES = (
    ("globe", "Whole planet", "planet", -90.0, 90.0),
    ("northern_half", "Northern Hemisphere", "half", 0.0, 90.0),
    ("southern_half", "Southern Hemisphere", "half", -90.0, 0.0),
    ("60N_90N", "Arctic (60°N to 90°N)", "belt", 60.0, 90.0),
    ("30N_60N", "Northern temperate belt (30°N to 60°N)", "belt", 30.0, 60.0),
    ("00N_30N", "Northern tropics (equator to 30°N)", "belt", 0.0, 30.0),
    ("30S_00N", "Southern tropics (30°S to equator)", "belt", -30.0, 0.0),
    ("60S_30S", "Southern temperate belt (60°S to 30°S)", "belt", -60.0, -30.0),
    ("90S_60S", "Antarctic (90°S to 60°S)", "belt", -90.0, -60.0),
    ("mauna_loa", "Mauna Loa, Hawaii", "station", 19.54, 19.54),
)

# The mean of each calendar month of 1850 to 1900 is the zero, so that summers are compared with summers.
PREPARE_SQL = f"""
CREATE TABLE warmth AS
WITH t AS (SELECT zone_code, part AS surface, month, year(month) AS year, value FROM readings
           WHERE measure = 'temperature'),
zero AS (SELECT zone_code, surface, month(month) AS m, avg(value) AS zero FROM t
         WHERE year BETWEEN {FIRST} AND {LAST} GROUP BY ALL)
SELECT t.*, t.value - zero AS warmer FROM t JOIN zero z ON z.zone_code = t.zone_code AND z.surface = t.surface
    AND z.m = month(t.month)"""  # noqa: S608

SQL: dict[str, str] = {
    "fct_temperature_month": """
SELECT w.zone_code, w.surface, w.month, z.zone, w.year, round(warmer, 2) AS warmer_than_1850_1900_c,
    round(value, 2) AS warmer_than_1991_2020_c,
    rank() OVER (PARTITION BY w.zone_code, w.surface, month(w.month) ORDER BY warmer DESC)::INT AS warmest_rank
FROM warmth w JOIN zones z USING (zone_code) ORDER BY ALL""",
    "fct_temperature_year": """
WITH years AS (
    SELECT zone_code, surface, year, count(*)::INT AS months, count(*) = 12 AS is_whole, avg(warmer) AS warmer,
        avg(value) AS value FROM warmth GROUP BY ALL
)
SELECT y.zone_code, y.surface, y.year, z.zone, months, is_whole, round(warmer, 2) AS warmer_than_1850_1900_c,
    round(value, 2) AS warmer_than_1991_2020_c,
    CASE WHEN is_whole THEN round(avg(warmer) FILTER (is_whole) OVER ten, 2) END AS mean_10y_c,
    CASE WHEN is_whole THEN rank() OVER (PARTITION BY zone_code, surface, is_whole ORDER BY warmer DESC) END::INT
        AS warmest_rank
FROM years y JOIN zones z USING (zone_code)
WINDOW ten AS (PARTITION BY zone_code, surface ORDER BY year RANGE BETWEEN 9 PRECEDING AND CURRENT ROW)
ORDER BY 1, 2, 3""",
    "fct_gas_month": """
SELECT g.measure AS gas, g.zone_code, g.month, CASE g.measure WHEN 'CO2' THEN 'Carbon dioxide' WHEN 'CH4' THEN 'Methane'
        ELSE 'Nitrous oxide' END AS gas_name, z.zone, year(g.month) AS year, round(g.value, 2) AS amount,
    round(g.trend, 2) AS without_seasons, CASE g.measure WHEN 'CO2' THEN 'ppm' ELSE 'ppb' END AS unit,
    round(g.value - b.value, 2) AS change_1y, round(g.value - t.value, 2) AS change_10y
FROM readings g JOIN zones z USING (zone_code)
LEFT JOIN readings b ON b.measure = g.measure AND b.zone_code = g.zone_code AND b.month = g.month - INTERVAL 1 YEAR
LEFT JOIN readings t ON t.measure = g.measure AND t.zone_code = g.zone_code AND t.month = g.month - INTERVAL 10 YEAR
WHERE g.measure IN ('CO2', 'CH4', 'N2O') ORDER BY 1, 2, 3""",
    "fct_sea_ice_month": """
WITH ice AS (
    SELECT zone_code, month, year(month) AS year, max(value) FILTER (measure = 'ice_extent') AS extent,
        max(value) FILTER (measure = 'ice_area') AS area FROM readings WHERE measure LIKE 'ice%' GROUP BY ALL
),
usual AS (SELECT zone_code, month(month) AS m, avg(extent) AS usual FROM ice WHERE year BETWEEN 1981 AND 2010
          GROUP BY ALL)
SELECT i.zone_code, i.month, CASE i.zone_code WHEN 'northern_half' THEN 'Arctic' ELSE 'Antarctic' END AS sea, i.year,
    extent AS extent_million_km2, area AS area_million_km2,
    round(100 * (extent / nullif(usual, 0) - 1), 1) AS vs_1981_2010_pct,
    rank() OVER (PARTITION BY i.zone_code, month(i.month) ORDER BY extent)::INT AS smallest_rank
FROM ice i JOIN usual u ON u.zone_code = i.zone_code AND u.m = month(i.month) WHERE extent IS NOT NULL ORDER BY 1, 2""",
    "fct_sea_level_month": """
WITH l AS (SELECT month, value FROM readings WHERE measure = 'sea_level'),
first AS (SELECT avg(value) AS zero FROM l WHERE year(month) = 1993)
SELECT l.month, year(l.month) AS year, round(l.value - zero, 1) AS rise_since_1993_mm,
    round(l.value - b.value, 1) AS change_10y_mm
FROM l CROSS JOIN first LEFT JOIN l b ON b.month = l.month - INTERVAL 10 YEAR
ORDER BY 1""",
}

# One row for each year, made from the tables above. A mean of a year needs twelve months.
YEAR_SQL = """
WITH gas AS (
    SELECT year, gas, zone_code, avg(amount) AS mean FROM fct_gas_month GROUP BY ALL HAVING count(*) = 12
),
gases AS (
    SELECT year, max(mean) FILTER (zone_code = 'mauna_loa') AS co2, max(mean) FILTER (gas = 'CH4') AS ch4,
        max(mean) FILTER (gas = 'N2O') AS n2o FROM gas GROUP BY 1
),
ice AS (
    SELECT year, max(extent_million_km2) FILTER (sea = 'Arctic' AND month(month) = 9) AS arctic,
        max(extent_million_km2) FILTER (sea = 'Antarctic' AND month(month) = 2) AS antarctic
    FROM fct_sea_ice_month GROUP BY 1
),
level AS (SELECT year, avg(rise_since_1993_mm) AS mm FROM fct_sea_level_month GROUP BY 1 HAVING count(*) >= 11),
parts AS (
    SELECT year, max(warmer_than_1850_1900_c) FILTER (surface = 'land') AS land,
        max(warmer_than_1850_1900_c) FILTER (surface = 'ocean') AS ocean,
        max(warmer_than_1850_1900_c) FILTER (zone_code = '60N_90N') AS arctic
    FROM fct_temperature_year GROUP BY 1
)
SELECT t.year, t.is_whole, t.months, t.warmer_than_1850_1900_c, t.warmest_rank, t.mean_10y_c,
    p.land AS land_warmer_c, p.ocean AS ocean_warmer_c, p.arctic AS arctic_warmer_c,
    round(co2, 2) AS co2_ppm, round(co2 - lag(co2) OVER (ORDER BY t.year), 2) AS co2_change_ppm,
    round(ch4, 1) AS methane_ppb, round(n2o, 1) AS nitrous_oxide_ppb,
    i.arctic AS arctic_ice_september_million_km2, i.antarctic AS antarctic_ice_february_million_km2,
    round(l.mm, 1) AS sea_level_rise_since_1993_mm
FROM fct_temperature_year t JOIN parts p USING (year) LEFT JOIN gases USING (year) LEFT JOIN ice i USING (year)
LEFT JOIN level l USING (year) WHERE t.zone_code = 'globe' AND t.surface = 'land_ocean' ORDER BY 1"""
