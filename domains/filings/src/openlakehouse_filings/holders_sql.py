"""SQL of what large investors hold (ADR-0155)."""

from __future__ import annotations

# Which reports count for the quarter {period}: the newest whole report of each manager, and what later ones add to it.
# Managers report their value in dollars since 3 January 2023, before in thousands of dollars.
REPORTS_SQL = """
WITH typed AS (
  SELECT accession_number AS accession, lpad(trim(cik), 10, '0') AS manager_id,
    try_strptime(upper(filing_date), '%d-%b-%Y')::DATE AS filed_on,
    try_strptime(upper(periodofreport), '%d-%b-%Y')::DATE AS period_end,
    coalesce(upper(trim(isamendment)), 'N') IN ('Y', 'TRUE', '1') AND upper(amendmenttype) LIKE 'NEW%' AS adds,
    coalesce(try_cast(amendmentno AS INTEGER), 0) AS amendment,
    trim(filingmanager_name) AS name, trim(filingmanager_city) AS city,
    upper(trim(filingmanager_stateorcountry)) AS place
  FROM {reports} WHERE submissiontype LIKE '13F-HR%'
  QUALIFY row_number() OVER (PARTITION BY accession_number ORDER BY _ingested_at DESC) = 1
), whole AS (
  SELECT manager_id, arg_max(accession, (filed_on, amendment, accession)) AS accession,
    max(filed_on) AS filed_on
  FROM typed WHERE period_end = DATE '{period}' AND NOT adds GROUP BY manager_id
)
SELECT t.*, CASE WHEN t.filed_on < DATE '2023-01-03' THEN 1000 ELSE 1 END AS unit
FROM typed t LEFT JOIN whole w USING (manager_id)
WHERE t.period_end = DATE '{period}'
  AND (t.accession = w.accession OR (t.adds AND (w.filed_on IS NULL OR t.filed_on >= w.filed_on)))
"""

# The holdings of these reports, one row for each manager, security and kind. The price of a share, which is the value
# divided by the shares, tells mistakes: where all of a report is a thousand times off, the manager wrote thousands of
# dollars, and that is corrected. A single row that is far off is set aside.
HOLDINGS_SQL = """
WITH typed AS (
  SELECT r.manager_id, r.accession, r.unit, upper(trim(h.cusip)) AS security_id,
    CASE WHEN upper(h.putcall) LIKE 'PUT%' THEN 'Put' WHEN upper(h.putcall) LIKE 'CALL%' THEN 'Call'
      WHEN upper(trim(h.sshprnamttype)) = 'PRN' THEN 'Bond' ELSE 'Shares' END AS position,
    trim(h.nameofissuer) AS issuer, trim(h.titleofclass) AS class, nullif(upper(trim(h.figi)), '') AS figi,
    try_cast(h.value AS DOUBLE) * r.unit AS value_usd, try_cast(h.sshprnamt AS DOUBLE) AS shares,
    h._batch_id, h._ingested_at
  FROM {holdings} h JOIN reports r ON h.accession_number = r.accession
  WHERE h.period = '{period}'
), judged AS (
  SELECT *, CASE
      WHEN NOT regexp_full_match(coalesce(security_id, ''), '[0-9A-Z*@#]{{9}}') THEN 'no number of the security'
      WHEN value_usd IS NULL OR shares IS NULL THEN 'a figure is missing'
      WHEN value_usd < 0 OR shares < 0 THEN 'a figure below zero'
    END AS reason,
    CASE WHEN value_usd > 0 AND shares > 0 THEN value_usd / shares END AS price
  FROM typed
), common AS (
  SELECT security_id, position = 'Bond' AS bond, median(price) AS price, count(DISTINCT manager_id) AS managers
  FROM judged WHERE reason IS NULL GROUP BY ALL
), scale AS (
  SELECT accession, median(j.price / c.price) AS off
  FROM judged j JOIN common c ON c.security_id = j.security_id AND c.bond = (j.position = 'Bond')
  WHERE j.reason IS NULL AND c.managers >= 5 AND j.price > 0 GROUP BY accession
), corrected AS (
  SELECT j.* REPLACE (value_usd * f.factor AS value_usd,
      CASE WHEN reason IS NULL AND c.managers >= 5 AND j.price * f.factor / c.price NOT BETWEEN 0.1 AND 10
        THEN 'a price far from that of the others' ELSE reason END AS reason), f.factor <> 1 AS is_corrected
  FROM judged j LEFT JOIN common c ON c.security_id = j.security_id AND c.bond = (j.position = 'Bond')
  LEFT JOIN scale s USING (accession)
  CROSS JOIN LATERAL (SELECT CASE WHEN s.off BETWEEN 0.0005 AND 0.002 THEN 1000
    WHEN s.off BETWEEN 500 AND 2000 THEN 0.001 ELSE 1 END AS factor) f
)
SELECT manager_id, DATE '{period}' AS period_end, security_id, position, reason, max(issuer) AS issuer,
  max(class) AS class, max(figi) AS figi, sum(shares) AS shares, sum(value_usd) AS value_usd,
  bool_or(is_corrected) AS is_corrected, any_value(_batch_id) AS _batch_id, max(_ingested_at) AS _ingested_at
FROM corrected GROUP BY manager_id, security_id, position, reason
"""

MANAGERS_SQL = """
SELECT manager_id, arg_max(name, period_end) AS name, arg_max(city, period_end) AS city,
  arg_max(place, period_end) AS place, min(period_end) AS first_period, max(period_end) AS last_period
FROM {managers} GROUP BY manager_id
"""

DIM_MANAGER_SQL = """
SELECT m.manager_id, m.name, m.city, s.state_code, coalesce(s.state, p.province) AS state, s.region,
  CASE WHEN s.state_code IS NOT NULL THEN 'USA' WHEN p.code IS NOT NULL THEN 'CAN' ELSE c.country_code END
    AS country_code,
  CASE WHEN s.state_code IS NOT NULL THEN 'United States' WHEN p.code IS NOT NULL THEN 'Canada' ELSE c.country END
    AS country,
  m.first_period, m.last_period
FROM m LEFT JOIN states s ON s.state_code = m.place LEFT JOIN provinces p ON p.code = m.place
LEFT JOIN countries c ON c.code = m.place ORDER BY m.manager_id
"""

# The name that most managers write, because each writes its own.
DIM_SECURITY_SQL = """
WITH names AS (
  SELECT security_id, upper(issuer) AS issuer, upper(class) AS class, count(*) AS n, max(figi) AS figi,
    min(period_end) AS first_period, max(period_end) AS last_period
  FROM {holdings} GROUP BY ALL
)
SELECT security_id, arg_max(issuer, (n, issuer)) AS issuer, arg_max(class, (n, class)) AS class, max(figi) AS figi,
  min(first_period) AS first_period, max(last_period) AS last_period
FROM names GROUP BY security_id ORDER BY security_id
"""

# Everything of one quarter, against the quarter before where the manager reported it. What was sold has a row too.
# After a share split, everybody has the same multiple of the shares without buying any: where a tenth of the managers
# has exactly the same new number for each old share, the shares before are counted in new ones.
FACT_SQL = """
WITH now AS (SELECT * FROM {holdings} WHERE period_end = DATE '{period}'),
old AS (SELECT * FROM {holdings} WHERE period_end = DATE '{earlier}'),
ratios AS (
  SELECT security_id, round(n.shares / o.shares, 2) AS ratio, count(*) AS managers
  FROM now n JOIN old o USING (manager_id, security_id, position)
  WHERE position = 'Shares' AND o.shares >= 100 AND n.shares > 0 GROUP BY ALL
), splits AS (
  SELECT security_id, arg_max(ratio, managers) FILTER (ratio NOT BETWEEN 0.67 AND 1.49) AS split
  FROM ratios GROUP BY security_id
  HAVING max(managers) FILTER (ratio NOT BETWEEN 0.67 AND 1.49) >= greatest(5, 0.1 * sum(managers))
), before AS (
  SELECT o.* REPLACE (CASE WHEN position = 'Bond' THEN o.shares ELSE o.shares * coalesce(p.split, 1) END AS shares)
  FROM old o LEFT JOIN splits p USING (security_id)
),
here AS (SELECT DISTINCT manager_id FROM now), there AS (SELECT DISTINCT manager_id FROM before),
total AS (SELECT manager_id, sum(value_usd) FILTER (position IN ('Shares', 'Bond')) AS value_usd FROM now GROUP BY 1)
SELECT manager_id, DATE '{period}' AS period_end, security_id, position,
  coalesce(n.shares, 0) AS shares, coalesce(n.value_usd, 0) AS value_usd,
  CASE WHEN position IN ('Shares', 'Bond') THEN 100 * coalesce(n.value_usd, 0) / nullif(t.value_usd, 0) END
    AS share_of_portfolio_pct,
  CASE WHEN k.manager_id IS NOT NULL THEN coalesce(n.shares, 0) - coalesce(b.shares, 0) END AS change_shares,
  CASE WHEN k.manager_id IS NOT NULL THEN 100 * (coalesce(n.shares, 0) / nullif(b.shares, 0) - 1) END AS change_pct,
  CASE WHEN k.manager_id IS NULL THEN 'Unknown' WHEN b.shares IS NULL THEN 'New' WHEN n.shares IS NULL THEN 'Sold'
    WHEN n.shares > b.shares + 1 THEN 'More' WHEN n.shares < b.shares - 1 THEN 'Less' ELSE 'Same' END AS change
FROM now n FULL JOIN before b USING (manager_id, security_id, position)
JOIN here USING (manager_id) LEFT JOIN there k USING (manager_id) LEFT JOIN total t USING (manager_id)
ORDER BY manager_id, security_id, position
"""

MANAGER_QUARTER_SQL = """
WITH ranked AS (
  SELECT *, row_number() OVER (PARTITION BY manager_id, period_end ORDER BY value_usd DESC, security_id) AS n
  FROM {facts} WHERE position IN ('Shares', 'Bond')
), sums AS (
  SELECT manager_id, period_end, sum(value_usd) AS value_usd, count(*) FILTER (change <> 'Sold') AS positions,
    sum(share_of_portfolio_pct) FILTER (n <= 10) AS top10_pct,
    CASE WHEN bool_or(change = 'Unknown') THEN NULL ELSE count(*) FILTER (change = 'New') END AS new_positions,
    CASE WHEN bool_or(change = 'Unknown') THEN NULL ELSE count(*) FILTER (change = 'Sold') END AS sold_positions
  FROM ranked GROUP BY manager_id, period_end
), options AS (
  SELECT manager_id, period_end, sum(value_usd) AS options_usd
  FROM {facts} WHERE position IN ('Put', 'Call') GROUP BY manager_id, period_end
)
SELECT s.*, coalesce(o.options_usd, 0) AS options_usd, s.value_usd - b.value_usd AS change_usd,
  100 * (s.value_usd / nullif(b.value_usd, 0) - 1) AS change_pct,
  rank() OVER (PARTITION BY s.period_end ORDER BY s.value_usd DESC) AS size_rank
FROM sums s LEFT JOIN options o USING (manager_id, period_end)
LEFT JOIN sums b ON b.manager_id = s.manager_id AND b.period_end = last_day(s.period_end - INTERVAL 3 MONTH)
ORDER BY s.period_end, size_rank
"""

SECURITY_QUARTER_SQL = """
SELECT security_id, period_end, count(*) FILTER (position = 'Shares' AND change <> 'Sold') AS holders,
  coalesce(sum(shares) FILTER (position = 'Shares'), 0) AS shares_held,
  coalesce(sum(value_usd) FILTER (position IN ('Shares', 'Bond')), 0) AS value_usd,
  sum(change_shares) FILTER (position = 'Shares') AS change_shares,
  count(*) FILTER (position = 'Shares' AND change IN ('New', 'More')) AS buyers,
  count(*) FILTER (position = 'Shares' AND change IN ('Sold', 'Less')) AS sellers,
  coalesce(sum(value_usd) FILTER (position = 'Put'), 0) AS puts_usd,
  coalesce(sum(value_usd) FILTER (position = 'Call'), 0) AS calls_usd
FROM {facts} GROUP BY security_id, period_end ORDER BY period_end, security_id
"""
