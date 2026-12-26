"""The SQL of the agriculture pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# Tonnes in one unit. A bale of cotton has 480 pounds. CWE: the weight of the carcass.
TONNES = {
    "(1000 MT)": 1000.0,
    "(1000 MT CWE)": 1000.0,
    "(MT)": 1.0,
    "(1000 60 KG BAGS)": 60.0,
    "1000 480 lb. Bales": 217.7243376,
}
# The USDA's code of each amount.
AMOUNTS = {
    "beginning_stocks": "020",
    "production": "028",
    "imports": "057",
    "total_supply": "086",
    "exports": "088",
    "ending_stocks": "176",
    "total_use": "178",
}
AREA = "004"

# From one row for each amount to one row for each product, country and year. Living animals are counted in heads, so
# they are left out. A year in which nothing was grown, traded or stored says nothing, so it is left out as well.
SILVER_SQL = f"""
WITH wanted AS (
    SELECT * REPLACE (trim(unit) AS unit), try_cast(market_year AS BIGINT) AS year, try_cast(value AS DOUBLE) AS amount
    FROM batch
    WHERE attribute_code IN ({", ".join(f"'{c}'" for c in (*AMOUNTS.values(), AREA))}) AND product_code NOT LIKE '00%'
), wide AS (
    SELECT product_code, country_code, market_year AS raw_year, any_value(product) AS product,
           any_value(country) AS country, any_value(year) AS market_year,
           max(try_cast(updated_year || '-' || updated_month || '-01' AS DATE)) AS updated,
           max(unit) FILTER (attribute_code <> '{AREA}') AS unit,
           count(DISTINCT unit) FILTER (attribute_code <> '{AREA}') > 1 AS mixed,
           count(*) <> count(DISTINCT attribute_code) AS twice,
           count(*) <> count(CASE WHEN isfinite(amount) THEN 1 END) AS unreadable,
           {", ".join(f"max(amount) FILTER (attribute_code = '{c}') AS {n}" for n, c in AMOUNTS.items())},
           max(amount) FILTER (attribute_code = '{AREA}') AS area,
           any_value(_batch_id) AS _batch_id, any_value(_ingested_at) AS _ingested_at
    FROM wanted GROUP BY product_code, country_code, market_year
)
SELECT w.product_code, w.country_code, w.market_year, w.raw_year, w.product, w.country, w.updated,
       {", ".join(f"w.{n} * u.tonnes AS {n}_t" for n in AMOUNTS)}, w.area * 1000 AS area_ha,
       w._batch_id, w._ingested_at,
       CASE
           WHEN w.market_year IS NULL OR w.country_code IS NULL THEN 'missing year or country'
           WHEN w.twice THEN 'two values for one amount'
           WHEN w.unreadable THEN 'not a number'
           WHEN w.mixed OR u.tonnes IS NULL THEN 'unknown unit'
           WHEN w.production IS NULL OR w.imports IS NULL OR w.exports IS NULL OR w.total_supply IS NULL
               OR w.total_use IS NULL THEN 'missing amount'
           WHEN least(w.production, w.imports, w.exports, coalesce(w.beginning_stocks, 0),
               coalesce(w.ending_stocks, 0), coalesce(w.area, 0)) < 0 THEN 'negative amount'
           WHEN greatest(abs(coalesce(w.beginning_stocks, 0) + w.production + w.imports - w.total_supply),
               abs(w.total_supply - w.total_use)) > greatest(2, 0.01 * w.total_supply)
               THEN 'the balance does not add up'
       END AS reason
FROM wide w LEFT JOIN units u USING (unit)
WHERE NOT coalesce(w.total_supply = 0 AND w.total_use = 0 AND w.production = 0 AND NOT w.unreadable, false)
"""

# Not every product has the USDA's "domestic consumption", so what a country used is what neither left nor stayed.
FACT_SQL = """
WITH used AS (
    SELECT *, total_use_t - exports_t - coalesce(ending_stocks_t, 0) AS domestic_use_t FROM balances
)
SELECT u.product_code, u.country_code, u.market_year, u.area_ha, u.production_t, u.imports_t, u.exports_t,
       u.domestic_use_t, u.beginning_stocks_t, u.ending_stocks_t,
       CASE WHEN u.area_ha > 0 THEN u.production_t / u.area_ha END AS production_t_per_ha,
       u.production_t / nullif(sum(u.production_t) OVER world, 0) AS share_of_world_production,
       u.ending_stocks_t / nullif(greatest(u.domestic_use_t, 0) + u.exports_t, 0) AS stocks_to_use,
       CASE WHEN p.production_t > 0 THEN u.production_t / p.production_t - 1 END AS production_change,
       u.updated
FROM used u LEFT JOIN used p
  ON p.product_code = u.product_code AND p.country_code = u.country_code AND p.market_year = u.market_year - 1
WINDOW world AS (PARTITION BY u.product_code, u.market_year)
ORDER BY u.product_code, u.country_code, u.market_year
"""

COUNTRY_SQL = """
SELECT b.country_code, arg_max(b.country, b.updated) AS country_name, r.iso3, coalesce(r.region, 'Other') AS region,
       coalesce(r.is_group, false) AS is_group, min(b.market_year) AS first_year, max(b.market_year) AS last_year,
       count(DISTINCT b.product_code) AS products
FROM balances b LEFT JOIN regions r USING (country_code)
GROUP BY ALL ORDER BY b.country_code
"""

PRODUCT_SQL = """
SELECT b.product_code, arg_max(b.product, b.updated) AS product_name, any_value(g.product_group) AS product_group,
       any_value(g.price_commodity) AS price_commodity,
       contains(arg_max(b.product, b.updated), '(Local)') AS is_local_year, min(b.market_year) AS first_year,
       max(b.market_year) AS last_year, count(DISTINCT b.country_code) AS countries
FROM balances b JOIN goods g USING (product_code)
GROUP BY b.product_code ORDER BY b.product_code
"""
