"""The SQL of hedge funds and funding markets, for DuckDB. Kept apart from the steps, so that tests can run it alone.
``v`` has one row for each series and day: code, day and value. The names come from ``names.py`` as small tables."""

from __future__ import annotations

# Preliminary numbers of repo are replaced by final ones about a quarter later: the final one wins.
OBSERVATIONS_SQL = """
SELECT dataset, regexp_replace(mnemonic, '^(FPF|MMF|REPO)-|-[A-Z]$', '', 'g') AS code, day, value, is_final
FROM (SELECT *, NOT ends_with(mnemonic, '-P') AS is_final FROM long WHERE value IS NOT NULL)
QUALIFY row_number() OVER (PARTITION BY dataset, code, day ORDER BY is_final DESC) = 1
ORDER BY dataset, code, day
"""

_YEAR_BEFORE = "last_day(c.{day} - INTERVAL 1 YEAR)"

STRATEGY_SQL = f"""
WITH parts AS (
  SELECT s.strategy_key, v.day AS quarter_end, v.code[length('STRATEGY_' || s.code) + 2:] AS measure, v.value
  FROM v JOIN strategies s ON starts_with(v.code, 'STRATEGY_' || s.code || '_')
  UNION ALL
  SELECT 'all', day, code[8:], value FROM v WHERE code IN ('ALLQHF_COUNT', 'ALLQHF_GAV_SUM', 'ALLQHF_NAV_SUM',
    'ALLQHF_GNE_SUM')
  UNION ALL
  SELECT 'all', day, 'BORROWING_SUM', sum(value) FROM v WHERE code IN (SELECT 'BORROW_' || code || '_SUM' FROM lenders)
  GROUP BY day
), c AS (
  SELECT strategy_key, quarter_end, max(value) FILTER (measure = 'COUNT')::BIGINT AS funds,
    max(value) FILTER (measure = 'GAV_SUM') AS gross_assets_usd,
    max(value) FILTER (measure = 'NAV_SUM') AS net_assets_usd,
    max(value) FILTER (measure = 'BORROWING_SUM') AS borrowing_usd,
    max(value) FILTER (measure = 'GNE_SUM') AS exposure_usd,
    max(value) FILTER (measure = 'GROSSRETURN_NAVWMEAN') AS gross_return_pct,
    max(value) FILTER (measure = 'NETRETURN_NAVWMEAN') AS net_return_pct,
    max(value) FILTER (measure = 'CASHRATIO_NAVWMEAN') AS cash_pct
  FROM parts GROUP BY ALL
)
SELECT c.*, c.gross_assets_usd / nullif(c.net_assets_usd, 0) AS leverage,
  c.exposure_usd / nullif(c.net_assets_usd, 0) AS exposure_ratio,
  100 * (c.net_assets_usd / nullif(y.net_assets_usd, 0) - 1) AS net_assets_change_1y_pct
FROM c LEFT JOIN c y ON y.strategy_key = c.strategy_key AND y.quarter_end = {_YEAR_BEFORE.format(day="quarter_end")}
ORDER BY c.quarter_end, c.strategy_key
"""

EXPOSURE_SQL = """
WITH c AS (
  SELECT a.asset_class, v.day AS quarter_end,
    max(value) FILTER (v.code = 'ASSETCLASS_' || a.code || '_LGNE_SUM') AS long_usd,
    max(value) FILTER (v.code = 'ASSETCLASS_' || a.code || '_SGNE_SUM') AS short_usd,
    max(value) FILTER (v.code = 'ASSETCLASS_' || a.code || '_GNE_SUM') AS exposure_usd,
    max(value) FILTER (v.code = 'ASSETCLASS_' || a.code || '_N10_GNE_SUM') AS top_10_funds_pct
  FROM v JOIN asset_classes a ON starts_with(v.code, 'ASSETCLASS_' || a.code || '_')
  GROUP BY ALL
)
SELECT asset_class, quarter_end, long_usd, short_usd, long_usd - short_usd AS net_usd, exposure_usd,
  100 * exposure_usd / sum(exposure_usd) OVER (PARTITION BY quarter_end) AS share_pct, top_10_funds_pct
FROM c WHERE exposure_usd IS NOT NULL ORDER BY quarter_end, asset_class
"""

LENDER_SQL = """
SELECT l.lender, v.day AS quarter_end, v.value AS borrowing_usd,
  100 * v.value / sum(v.value) OVER (PARTITION BY v.day) AS share_pct
FROM v JOIN lenders l ON v.code = 'BORROW_' || l.code || '_SUM' ORDER BY v.day, l.lender
"""

INVESTOR_SQL = """
SELECT i.investor, v.day AS quarter_end, v.value AS share_pct
FROM v JOIN investors i ON v.code = i.code || '_NAVWMEAN' ORDER BY v.day, i.investor
"""

STRESS_SQL = """
SELECT s.scenario, v.day AS quarter_end, max(value) FILTER (v.code = 'ALLQHF_' || s.code || '_P50') AS middle_fund_pct,
  max(value) FILTER (v.code = 'ALLQHF_' || s.code || '_P5') AS worst_20th_pct
FROM v JOIN stress s ON v.code IN ('ALLQHF_' || s.code || '_P50', 'ALLQHF_' || s.code || '_P5')
GROUP BY ALL ORDER BY quarter_end, s.scenario
"""

# The terms of 2 to 30 days are one code before August 2025 and two codes after it. Their rate is weighted by volume.
REPO_SQL = """
WITH c AS (
  SELECT m.market_key, p.kind, p.part, p.code, v.day, max(value) FILTER (v.code LIKE '%\\_AR\\_%' ESCAPE '\\') AS rate,
    max(value) FILTER (v.code LIKE '%\\_TV\\_%' ESCAPE '\\') AS volume, bool_and(v.is_final) AS is_final
  FROM v JOIN markets m ON starts_with(v.code, m.code || '_')
  JOIN parts p ON v.code IN (m.code || '_AR_' || p.code, m.code || '_TV_' || p.code)
  GROUP BY ALL
)
SELECT market_key, kind, part, day,
  CASE WHEN count(*) = 1 THEN max(rate) ELSE sum(rate * volume) FILTER (rate IS NOT NULL)
    / nullif(sum(volume) FILTER (rate IS NOT NULL), 0) END AS rate_pct,
  sum(volume) AS volume_usd, bool_and(is_final) AS is_final
FROM c GROUP BY ALL ORDER BY day, market_key, kind, part
"""

MONEY_FUND_SQL = f"""
WITH c AS (
  SELECT a.asset, v.day AS month_end, v.value AS amount_usd
  FROM v JOIN fund_assets a ON v.code = 'MMF_' || a.code || '_TOT'
)
SELECT c.asset, c.month_end, c.amount_usd,
  100 * c.amount_usd / sum(c.amount_usd) OVER (PARTITION BY c.month_end) AS share_pct,
  100 * (c.amount_usd / nullif(y.amount_usd, 0) - 1) AS change_1y_pct
FROM c LEFT JOIN c y ON y.asset = c.asset AND y.month_end = {_YEAR_BEFORE.format(day="month_end")}
ORDER BY c.month_end, c.asset
"""

# What should be the same number twice: the parts and the total that the OFR names. In percent, the largest difference.
SUMS_SQL = """
WITH s AS (
  SELECT 'net assets of the strategies' AS what, day, sum(value) FILTER (code LIKE 'STRATEGY%') AS parts,
    max(value) FILTER (code = 'ALLQHF_NAV_SUM') AS total
  FROM v WHERE code = 'ALLQHF_NAV_SUM' OR code IN (SELECT 'STRATEGY_' || code || '_NAV_SUM' FROM strategies)
  GROUP BY day
  UNION ALL
  SELECT 'exposure by asset class', day, sum(value) FILTER (code LIKE 'ASSETCLASS%'),
    max(value) FILTER (code = 'ALLQHF_GNE_SUM')
  FROM v WHERE code = 'ALLQHF_GNE_SUM' OR code IN (SELECT 'ASSETCLASS_' || code || '_GNE_SUM' FROM asset_classes)
  GROUP BY day
  UNION ALL
  SELECT 'shares of the investors', day, sum(value), 100 FROM v
  WHERE code IN (SELECT code || '_NAVWMEAN' FROM investors) GROUP BY day
  UNION ALL
  SELECT 'assets of money market funds', day, sum(value) FILTER (code <> 'MMF_TOT'),
    max(value) FILTER (code = 'MMF_TOT')
  FROM v WHERE code = 'MMF_TOT' OR code IN (SELECT 'MMF_' || code || '_TOT' FROM fund_assets) GROUP BY day
  UNION ALL
  SELECT 'collateral of tri-party repo', day, sum(value) FILTER (code <> 'TRIV1_TV_TOT'),
    max(value) FILTER (code = 'TRIV1_TV_TOT')
  FROM v WHERE code IN ('TRIV1_TV_TOT', 'TRIV1_TV_T', 'TRIV1_TV_AG', 'TRIV1_TV_CORD', 'TRIV1_TV_O') GROUP BY day
)
SELECT what, count(total)::BIGINT AS days, max(100 * abs(coalesce(parts, 0) / total - 1)) AS off_pct
FROM s WHERE total IS NOT NULL GROUP BY what ORDER BY what
"""
