"""The SQL of the electricity pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

from .sources import DEMAND, IMPORTS, SOURCES, TOTAL

# ``items`` has the sources and the totals. ``sums`` has the names of Ember's sums, which are not kept.
SILVER_SQL = """
SELECT b.frequency,
       CASE WHEN b.area_type = 'Region'
            THEN coalesce(g.code, upper(replace(b.area, ' ', '_'))) ELSE b.iso3 END AS country_code,
       CASE b.frequency WHEN 'year' THEN try_strptime(b.period, '%Y')::DATE
                        ELSE try_strptime(b.period, '%Y-%m-%d')::DATE END AS period_start,
       i.item, try_cast(b.generation_twh AS DOUBLE) AS generation_twh, try_cast(b.capacity_gw AS DOUBLE) AS capacity_gw,
       try_cast(b.emissions_mt AS DOUBLE) AS emissions_mt,
       b.area, b.area_type = 'Region' AS is_group, b.continent, b.ember_region,
       coalesce(b.eu_member = 'True', false) AS is_eu_member, coalesce(b.oecd_member = 'True', false) AS is_oecd_member,
       coalesce(b.g20_member = 'True', false) AS is_g20_member,
       b.period, b.source, b.generation_twh AS raw_value, b._batch_id, b._ingested_at,
       CASE
           WHEN i.item IS NULL THEN 'unknown source'
           WHEN period_start IS NULL THEN 'unreadable period'
           WHEN NOT is_group AND NOT coalesce(regexp_full_match(b.iso3, '[A-Z]{3}'), false) THEN 'no ISO code'
           WHEN NOT coalesce(isfinite(try_cast(b.generation_twh AS DOUBLE)), false) THEN 'not a number'
           WHEN i.item <> 'net_imports' AND try_cast(b.generation_twh AS DOUBLE) NOT BETWEEN -1 AND 200000
               THEN 'impossible value'
           WHEN b.capacity_gw IS NOT NULL AND coalesce(try_cast(b.capacity_gw AS DOUBLE), -1) < 0
               THEN 'impossible capacity'
           WHEN b.emissions_mt IS NOT NULL AND coalesce(try_cast(b.emissions_mt AS DOUBLE), -1) < 0
               THEN 'impossible emissions'
       END AS reason
FROM batch b LEFT JOIN items i ON i.name = b.source LEFT JOIN group_codes g ON g.area = b.area
WHERE b.source NOT IN (SELECT name FROM sums)
"""

AREAS_SQL = """
SELECT country_code, arg_max(area, period_start) AS country_name, any_value(is_group) AS is_group,
       any_value(continent) AS continent, any_value(ember_region) AS ember_region,
       bool_or(is_eu_member) AS is_eu_member, bool_or(is_oecd_member) AS is_oecd_member,
       bool_or(is_g20_member) AS is_g20_member, any_value(_batch_id) AS _batch_id, max(_ingested_at) AS _ingested_at
FROM sorted WHERE reason IS NULL GROUP BY 1
"""

DIM_COUNTRY_SQL = """
SELECT a.* EXCLUDE (_batch_id, _ingested_at),
       year(min(o.period_start) FILTER (o.frequency = 'year')) AS first_year,
       year(max(o.period_start) FILTER (o.frequency = 'year')) AS last_year,
       min(o.period_start) FILTER (o.frequency = 'month') AS first_month,
       max(o.period_start) FILTER (o.frequency = 'month') AS last_month
FROM areas a JOIN observations o USING (country_code) GROUP BY ALL
"""

DIM_SOURCE_SQL = "SELECT source_key, source_name, source_group, is_clean, is_renewable, sort_order FROM sources"


def _when(frequency: str) -> str:
    return "year(o.period_start) AS year" if frequency == "year" else "o.period_start AS month"


def source_sql(frequency: str) -> str:
    """One row for each country, source and period."""
    capacity = "o.capacity_gw, " if frequency == "year" else ""
    return f"""
SELECT o.country_code, o.item AS source_key, {_when(frequency)}, o.generation_twh,
       round(100 * o.generation_twh / nullif(t.generation_twh, 0), 3) AS share_pct,
       round(o.generation_twh - b.generation_twh, 3) AS change_1y_twh, {capacity}o.emissions_mt
FROM observations o JOIN sources s ON s.source_key = o.item
LEFT JOIN observations t ON t.frequency = o.frequency AND t.country_code = o.country_code
      AND t.period_start = o.period_start AND t.item = '{TOTAL}'
LEFT JOIN observations b ON b.frequency = o.frequency AND b.country_code = o.country_code
      AND b.item = o.item AND b.period_start = o.period_start - INTERVAL 1 YEAR
WHERE o.frequency = '{frequency}'
"""


def _sum(keys: list[str], column: str = "generation_twh") -> str:
    return f"coalesce(sum({column}) FILTER (item IN ({', '.join(repr(k) for k in keys)})), 0)"


def country_sql(frequency: str) -> str:
    """One row for each country and period, with a column for each source and the shares that people ask for."""
    clean = [s.source_key for s in SOURCES if s.is_clean]
    renewable = [s.source_key for s in SOURCES if s.source_group == "Renewable"]
    fossil = [s.source_key for s in SOURCES if not s.is_clean]
    every = [s.source_key for s in SOURCES]
    return f"""
WITH o AS (SELECT * FROM observations WHERE frequency = '{frequency}'),
wide AS (
    SELECT country_code, period_start,
           max(generation_twh) FILTER (item = '{TOTAL}') AS generation_twh,
           max(generation_twh) FILTER (item = '{DEMAND}') AS demand_twh,
           max(generation_twh) FILTER (item = '{IMPORTS}') AS net_imports_twh,
           {", ".join(f"max(generation_twh) FILTER (item = '{k}') AS {k}_twh" for k in every)},
           {_sum(clean)} AS clean, {_sum(renewable)} AS renewable, {_sum(fossil)} AS fossil,
           {_sum(["solar", "wind"])} AS solar_wind, round({_sum(every, "emissions_mt")}, 3) AS emissions_mt
    FROM o GROUP BY 1, 2
)
SELECT o.country_code, {_when(frequency)},
       o.* EXCLUDE (country_code, period_start, clean, renewable, fossil, solar_wind),
       {", ".join(f"round(100 * o.{c} / nullif(o.generation_twh, 0), 2) AS {c}_pct" for c in ("clean", "renewable"))},
       {", ".join(f"round(100 * o.{c} / nullif(o.generation_twh, 0), 2) AS {c}_pct" for c in ("solar_wind", "fossil"))},
       round(1000 * o.emissions_mt / nullif(o.generation_twh, 0), 1) AS co2_g_per_kwh,
       round(100 * (o.demand_twh / nullif(b.demand_twh, 0) - 1), 2) AS demand_change_1y_pct
FROM wide o LEFT JOIN wide b
  ON b.country_code = o.country_code AND b.period_start = o.period_start - INTERVAL 1 YEAR
"""


# Ember's own totals: the sources have to add up to what was generated, and that and the imports to what was used.
TOTALS_SQL = f"""
WITH sums AS (
    SELECT frequency, country_code, period_start,
           sum(generation_twh) FILTER (item NOT IN ('{TOTAL}', '{DEMAND}', '{IMPORTS}')) AS parts,
           max(generation_twh) FILTER (item = '{TOTAL}') AS total,
           max(generation_twh) FILTER (item = '{DEMAND}') AS demand,
           coalesce(max(generation_twh) FILTER (item = '{IMPORTS}'), 0) AS imports
    FROM observations GROUP BY ALL
)
SELECT count(*), count_if(NOT coalesce(abs(parts - total) <= greatest(0.02, 0.005 * total), false)),
       count_if(NOT coalesce(abs(total + imports - demand) <= greatest(0.02, 0.005 * total), false))
FROM sums
"""
