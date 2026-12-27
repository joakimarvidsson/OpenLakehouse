"""SQL of the medicines pipeline (DuckDB)."""

from __future__ import annotations

SILVER_SQL = """
SELECT lpad(trim(ndc), 11, '0') AS product_code,
  date_trunc('month', strptime(as_of_date, '%m/%d/%Y'))::DATE AS month,
  strptime(as_of_date, '%m/%d/%Y')::DATE AS as_of_date,
  regexp_replace(upper(trim(ndc_description)), '\\s+', ' ', 'g') AS description,
  try_cast(nadac_per_unit AS DOUBLE) AS price_usd,
  try_strptime(effective_date, '%m/%d/%Y')::DATE AS price_since,
  CASE upper(trim(pricing_unit)) WHEN 'EA' THEN 'piece' WHEN 'ML' THEN 'milliliter' WHEN 'GM' THEN 'gram' END AS unit,
  CASE WHEN classification_for_rate_setting LIKE 'B%' THEN 'Brand'
       WHEN classification_for_rate_setting = 'G' THEN 'Generic' END AS kind,
  upper(trim(otc)) = 'Y' AS over_the_counter,
  try_cast(corresponding_generic_drug_nadac_per_unit AS DOUBLE) AS generic_price_usd
FROM raw
QUALIFY row_number() OVER (PARTITION BY product_code, month ORDER BY price_since DESC) = 1
ORDER BY month, description, product_code
"""

GOOD = "price_usd > 0 AND unit IS NOT NULL AND kind IS NOT NULL AND description <> ''"

# The words before the first number: ATORVASTATIN of ATORVASTATIN 20 MG TABLET. All of it where it begins with one.
_NAME = "coalesce(nullif(regexp_replace(regexp_extract(medicine, '^[^0-9(]+'), '[ ,.%-]+$', ''), ''), medicine)"
_TITLE = f"array_to_string(list_transform(string_split({_NAME}, ' '), lambda w: upper(w[1]) || lower(w[2:])), ' ')"

# The text for a product changes over the years, so its newest one is the medicine in all of them. Packages of one
# medicine that are sold in another unit than most are left out: their prices cannot be compared.
PREPARE_SQL = f"""
CREATE TABLE newest AS
  SELECT product_code, arg_max(description, month) AS medicine, arg_max(unit, month) AS unit FROM products GROUP BY 1;
CREATE TABLE units AS
  SELECT medicine, mode(unit ORDER BY unit) AS unit FROM newest GROUP BY 1;
CREATE TABLE priced AS
  SELECT p.* EXCLUDE (description), n.medicine FROM products p JOIN newest n USING (product_code)
  JOIN units u ON u.medicine = n.medicine AND u.unit = p.unit;
CREATE TABLE names AS SELECT medicine, unit, {_TITLE} AS name FROM units;
"""  # noqa: S608


def _change(years: int) -> str:
    """How the price of the same products changed. The price of a medicine can jump when a large bottle joins."""
    return f"""
  SELECT a.medicine, a.month, 100 * (median(a.price_usd / b.price_usd) - 1) AS pct
  FROM priced a JOIN priced b ON b.product_code = a.product_code AND b.month = a.month - INTERVAL {years} YEAR
  GROUP BY 1, 2"""  # noqa: S608


MONTH_SQL = f"""
WITH year_ago AS ({_change(1)})
SELECT p.medicine, p.month, year(p.month)::INT AS year, max(p.as_of_date) AS as_of_date, any_value(n.name) AS name,
  mode(p.kind ORDER BY p.kind) AS kind, any_value(n.unit) AS unit,
  round(median(p.price_usd), 5) AS price_usd, min(p.price_usd) AS lowest_price_usd,
  max(p.price_usd) AS highest_price_usd, round(any_value(y.pct), 1) AS change_1y_pct,
  round(median(p.generic_price_usd), 5) AS generic_price_usd, count(*)::INT AS products
FROM priced p JOIN names n USING (medicine) LEFT JOIN year_ago y USING (medicine, month)
GROUP BY p.medicine, p.month
ORDER BY p.medicine, p.month
"""  # noqa: S608

MEDICINE_SQL = f"""
WITH five AS ({_change(5)}),
kinds AS (
  SELECT medicine, mode(over_the_counter ORDER BY over_the_counter) AS over_the_counter FROM priced GROUP BY 1
)
SELECT m.medicine, m.name, m.kind, k.over_the_counter, m.unit, m.price_usd, m.as_of_date,
  m.month = (SELECT max(month) FROM months) AS is_current,
  m.change_1y_pct, round(f.pct, 1) AS change_5y_pct, m.generic_price_usd,
  round(m.price_usd / m.generic_price_usd, 1) AS times_generic_price, m.products,
  min(a.month) AS first_month, max(a.month) AS last_month
FROM months m JOIN months a USING (medicine) JOIN kinds k USING (medicine)
LEFT JOIN five f ON f.medicine = m.medicine AND f.month = m.month
GROUP BY ALL HAVING m.month = max(a.month)
ORDER BY m.medicine
"""  # noqa: S608
