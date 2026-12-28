"""SQL of the foods pipeline (DuckDB)."""

from __future__ import annotations

from .names import COLUMNS, RICH

FOOD_SQL = """
SELECT fdc_id::BIGINT AS food_id, trim(regexp_replace(description, '\\s+', ' ', 'g')) AS food, food_set,
       coalesce(category, 'Other') AS food_group, published::DATE AS published_on
FROM food_raw
"""

# A nutrient that was measured in several ways counts once, in the best way
AMOUNT_SQL = """
SELECT r.fdc_id::BIGINT AS food_id, w.nutrient_id, greatest(try_cast(r.amount AS DOUBLE), 0) AS amount
FROM nutrient_raw r JOIN ways w ON w.source_id = try_cast(r.nutrient_id AS INTEGER)
WHERE try_cast(r.amount AS DOUBLE) IS NOT NULL
  AND (try_cast(r.fdc_id AS BIGINT), w.nutrient_id) NOT IN (SELECT (food_id, nutrient_id) FROM mistakes)
QUALIFY row_number() OVER (PARTITION BY r.fdc_id, w.nutrient_id ORDER BY w.way, amount DESC) = 1
"""

# "1 cup" in the survey; an amount, a unit and more words elsewhere
PORTION_SQL = """
WITH read AS (
    SELECT fdc_id::BIGINT AS food_id, try_cast(seq_num AS INTEGER) AS seq, try_cast(grams AS DOUBLE) AS grams,
           trim(coalesce(description, concat_ws(' ',
               regexp_replace(try_cast(amount AS DECIMAL(12, 3))::VARCHAR, '\\.?0+$', ''),
               nullif(unit, 'undetermined'), modifier))) AS portion
    FROM portion_raw
)
SELECT food_id, row_number() OVER (PARTITION BY food_id ORDER BY seq NULLS LAST, grams, portion)::INTEGER AS portion_no,
       regexp_replace(portion, '\\s+', ' ', 'g') AS portion, grams
FROM read WHERE grams >= 0.01 AND portion <> ''
"""

# The survey has an amount for people who do not say how much they ate. That is the usual portion. Elsewhere it is the
# first that is named.
USUAL_SQL = """
WITH named AS (
    SELECT *, portion = 'Quantity not specified' AS is_usual,
           portion ILIKE 'guideline amount%' OR portion ILIKE '%cubic inch%' OR portion ILIKE '%surface inch%'
           OR portion ILIKE '%yields%' AS is_odd
    FROM portion
), best AS (
    SELECT * FROM named QUALIFY row_number() OVER (PARTITION BY food_id ORDER BY is_usual DESC, is_odd, portion_no) = 1
)
SELECT b.food_id, b.grams AS portion_g,
       CASE WHEN b.is_usual THEN coalesce(min_by(n.portion, n.portion_no), 'usual amount') ELSE b.portion END AS portion
FROM best b LEFT JOIN named n ON n.food_id = b.food_id AND n.grams = b.grams AND NOT n.is_usual AND NOT n.is_odd
GROUP BY b.food_id, b.grams, b.is_usual, b.portion
"""

_WIDE = ",\n       ".join(f"round(max(amount) FILTER (nutrient = '{n}'), 3) AS {c}" for c, n in COLUMNS.items())

FOOD_GOLD_SQL = f"""
WITH wide AS (
    SELECT food_id, {_WIDE},
       string_agg(nutrient, ', ' ORDER BY amount * portion_g / daily_value DESC)
           FILTER (NOT is_limit AND nutrient NOT IN ('Energy', 'Carbohydrate')
                   AND amount * portion_g / daily_value >= {RICH}) AS rich_in,
       string_agg(nutrient, ', ' ORDER BY amount * portion_g / daily_value DESC)
           FILTER (is_limit AND amount * portion_g / daily_value >= {RICH}) AS high_in
    FROM amount JOIN dim_nutrient USING (nutrient_id) LEFT JOIN usual USING (food_id) GROUP BY food_id
)
SELECT food_id, f.food, g.food_group_id, f.food_group, s.food_source, w.* EXCLUDE (food_id, rich_in, high_in),
       CASE WHEN energy_kcal >= 5 THEN round(protein_g / energy_kcal * 100, 2) END AS protein_per_100_kcal_g,
       u.portion, round(portion_g, 1) AS portion_g, round(energy_kcal * portion_g / 100) AS portion_kcal,
       round(protein_g * portion_g / 100, 1) AS portion_protein_g, rich_in, high_in, published_on
FROM food f JOIN wide w USING (food_id) JOIN sets s USING (food_set) JOIN dim_food_group g USING (food_group)
LEFT JOIN usual u USING (food_id)
ORDER BY food_id
"""  # noqa: S608

GROUP_SQL = """
SELECT row_number() OVER (ORDER BY food_group)::INTEGER AS food_group_id, food_group, count(*)::INTEGER AS foods
FROM food GROUP BY food_group ORDER BY food_group
"""

GROUP_GOLD_SQL = """
SELECT food_group_id, food_group, count(*)::INTEGER AS foods, round(median(energy_kcal)) AS energy_kcal,
       round(median(protein_g), 1) AS protein_g, round(median(fat_g), 1) AS fat_g,
       round(median(carbohydrate_g), 1) AS carbohydrate_g, round(median(sugar_g), 1) AS sugar_g,
       round(median(fiber_g), 1) AS fiber_g, round(median(sodium_mg)) AS sodium_mg
FROM fct_food GROUP BY food_group_id, food_group ORDER BY food_group_id
"""

AMOUNT_GOLD_SQL = """
SELECT food_id, nutrient_id, f.food, food_group_id, f.food_group, f.food_source, n.nutrient, n.unit,
       round(amount, 4) AS amount_per_100g, round(100 * amount / daily_value, 1) AS day_share_per_100g_pct,
       f.portion, f.portion_g, round(amount * f.portion_g / 100, 4) AS amount_per_portion,
       round(amount * f.portion_g / daily_value, 1) AS day_share_per_portion_pct,
       CASE WHEN f.energy_kcal >= 5 THEN round(amount / f.energy_kcal * 100, 4) END AS amount_per_100_kcal
FROM amount JOIN dim_nutrient n USING (nutrient_id) JOIN fct_food f USING (food_id)
ORDER BY nutrient_id, food_id
"""

PORTION_GOLD_SQL = """
SELECT food_id, portion_no, f.food, f.food_source,
       CASE WHEN p.portion = 'Quantity not specified' THEN 'usual amount' ELSE p.portion END AS portion,
       round(p.grams, 2) AS grams, round(f.energy_kcal * p.grams / 100) AS energy_kcal,
       round(f.protein_g * p.grams / 100, 1) AS protein_g
FROM portion p JOIN fct_food f USING (food_id) ORDER BY food_id, portion_no
"""
