"""The SQL of the emissions pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# Areas that are not countries but that people ask for. All other groups, such as "Asia (GCP)", overlap with each other
# and with the countries: they stay in Bronze.
AREAS = {
    "World": ("WORLD", "world"),
    "European Union (27)": ("EU27", "group"),
    "International aviation": ("AVIATION", "transport"),
    "International shipping": ("SHIPPING", "transport"),
}
KOSOVO = "XKX"  # has no ISO code; this is the one of the World Bank

_MT = {  # million tonnes in the file -> tonnes
    "co2_tonnes": "co2",
    "coal_tonnes": "coal_co2",
    "oil_tonnes": "oil_co2",
    "gas_tonnes": "gas_co2",
    "cement_tonnes": "cement_co2",
    "flaring_tonnes": "flaring_co2",
    "other_tonnes": "other_industry_co2",
    "land_use_tonnes": "land_use_change_co2",
    "consumption_tonnes": "consumption_co2",
    "cumulative_tonnes": "cumulative_co2",
    "greenhouse_gases_tonnes": "total_ghg",
    "methane_tonnes": "methane",
    "nitrous_oxide_tonnes": "nitrous_oxide",
}
FIGURES = tuple(_MT)
_VALUES = ",\n       ".join(f"round(1e6 * try_cast(b.{c} AS DOUBLE)) AS {name}" for name, c in _MT.items())
# A figure that is there but cannot be read, or an amount below zero where that is impossible. What a country takes up
# by its forests can be more than it emits, so land use and all gases together can be negative.
_UNREADABLE = " OR ".join(
    f"(b.{c} IS NOT NULL AND NOT coalesce(isfinite(try_cast(b.{c} AS DOUBLE)), false))"
    for c in (*_MT.values(), "population", "temperature_change_from_ghg")
)
_POSITIVE = ("co2", "coal_co2", "oil_co2", "gas_co2", "cement_co2", "flaring_co2", "cumulative_co2", "population")
_NEGATIVE = " OR ".join(f"try_cast(b.{c} AS DOUBLE) < 0" for c in _POSITIVE)

SILVER_SQL = f"""
SELECT coalesce(a.area_code, if(b.country = 'Kosovo', '{KOSOVO}', b.iso_code)) AS area_code,
       b.country AS area_name, coalesce(a.kind, 'country') AS kind, try_cast(b.year AS INTEGER) AS year,
       try_cast(try_cast(b.population AS DOUBLE) AS BIGINT) AS population,
       {_VALUES},
       round(try_cast(b.temperature_change_from_ghg AS DOUBLE), 6) AS warming_celsius,
       b.year AS raw_year, b._batch_id, b._ingested_at,
       CASE
           WHEN NOT coalesce(try_cast(b.year AS INTEGER) BETWEEN 1700 AND 2100, false) THEN 'unreadable year'
           WHEN {_UNREADABLE} THEN 'not a number'
           WHEN {_NEGATIVE} THEN 'impossible amount'
       END AS reason
FROM batch b LEFT JOIN areas a ON a.area_name = b.country
WHERE a.area_code IS NOT NULL OR b.country = 'Kosovo' OR length(b.iso_code) = 3
"""

DIM_AREA_SQL = """
SELECT area_code, any_value(area_name) AS area_name, any_value(kind) AS kind,
       if(any_value(kind) = 'country', area_code, NULL) AS country_code,
       min(year) FILTER (co2_tonnes > 0) AS first_year, max(year) FILTER (co2_tonnes IS NOT NULL) AS last_year
FROM observations GROUP BY area_code HAVING count(co2_tonnes) > 0
"""

YEAR_SQL = f"""
SELECT o.area_code, o.year, make_date(o.year, 12, 31) AS year_end, o.co2_tonnes,
       round(100 * (o.co2_tonnes / nullif(y.co2_tonnes, 0) - 1), 2) AS co2_change_pct,
       round(o.co2_tonnes / o.population, 3) AS co2_per_person_tonnes,
       round(100 * o.co2_tonnes / w.co2_tonnes, 3) AS share_of_world_pct,
       {", ".join(f"o.{c}" for c in FIGURES[1:])},
       round(100 * (o.consumption_tonnes / nullif(o.co2_tonnes, 0) - 1), 1) AS consumption_vs_co2_pct,
       round(o.greenhouse_gases_tonnes / o.population, 3) AS greenhouse_gases_per_person_tonnes,
       o.warming_celsius, o.population
FROM observations o
LEFT JOIN observations y ON y.area_code = o.area_code AND y.year = o.year - 1
LEFT JOIN observations w ON w.area_code = 'WORLD' AND w.year = o.year
WHERE o.co2_tonnes IS NOT NULL OR o.greenhouse_gases_tonnes IS NOT NULL
"""

# The countries, ships and planes have to add up to the world, and the fuels to the total.
CHECKS_SQL = """
WITH sums AS (
    SELECT year, sum(co2_tonnes) FILTER (kind IN ('country', 'transport')) AS parts,
           max(co2_tonnes) FILTER (area_code = 'WORLD') AS world, count(co2_tonnes) FILTER (kind = 'country') AS n
    FROM observations GROUP BY 1
),
fuels AS (
    SELECT abs(coalesce(coal_tonnes, 0) + coalesce(oil_tonnes, 0) + coalesce(gas_tonnes, 0) + coalesce(cement_tonnes, 0)
               + coalesce(flaring_tonnes, 0) + coalesce(other_tonnes, 0) - co2_tonnes) > 0.01 * co2_tonnes + 1000 AS off
    FROM observations WHERE co2_tonnes IS NOT NULL
)
SELECT (SELECT count(*) FROM sums), (SELECT count(*) FROM sums WHERE coalesce(abs(parts / world - 1) > 0.005, true)),
       (SELECT count(*) FROM fuels), (SELECT count(*) FROM fuels WHERE off),
       (SELECT arg_max(n, year) FROM sums WHERE world IS NOT NULL)
"""
