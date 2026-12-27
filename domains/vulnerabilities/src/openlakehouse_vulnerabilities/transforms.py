"""SQL of the security flaws, on DuckDB. ``rows_raw`` has the JSON of each record."""

from __future__ import annotations

FLAWS = """
SELECT cve_id, record->>'status' AS status, (record->>'published')::TIMESTAMP::DATE AS published_on,
    (record->>'modified')::TIMESTAMP::DATE AS changed_on, record->>'description' AS description,
    record->>'reported_by' AS reported_by,
    (record->>'score')::DOUBLE AS score, upper(nullif(record->>'severity', 'NONE')) AS severity,
    record->>'score_version' AS score_version, lower(record->>'attack_vector') AS attack_vector,
    lower(record->>'login') AS login_needed, lower(record->>'user_action') AS user_action,
    record->>'exploitation' AS exploitation, record->>'automatable' = 'yes' AS is_automatable,
    (record->>'has_patch')::BOOLEAN AS has_patch, (record->>'has_exploit')::BOOLEAN AS has_exploit,
    list_filter((record->'weaknesses')::VARCHAR[], lambda x: x LIKE 'CWE-%') AS weaknesses,
    (record->'affected')::VARCHAR[][] AS affected, (record->'named_first')::VARCHAR[][] AS named_first,
    (record->'named')::VARCHAR[][] AS named
FROM rows_raw
"""

# A maker says best what it made. Where it does not, the NVD does.
PRODUCTS = """
WITH own AS (
    SELECT cve_id, k.maker, p[2] AS product, i AS place, true AS is_main FROM (
        SELECT cve_id, unnest(affected) AS p, generate_subscripts(affected, 1) AS i FROM flaws_raw
    ) JOIN maker_keys k ON k.written = p[1]
), nvd AS (
    SELECT cve_id, k.maker,
        replace(replace(p[2], '\\', ''), '_', ' ') AS product, i AS place, i <= first AS is_main FROM (
        SELECT cve_id, unnest(list_concat(named_first, named)) AS p,
            generate_subscripts(list_concat(named_first, named), 1) AS i, len(named_first) AS first FROM flaws_raw
    ) JOIN maker_keys k ON k.written = p[1]
), both_ AS (
    SELECT * FROM own UNION ALL SELECT * FROM nvd WHERE cve_id NOT IN (SELECT cve_id FROM own)
)
SELECT cve_id, maker, coalesce(nullif(trim(product), ''), 'not said') AS product, min(place) AS place,
    bool_or(is_main) AS is_main
FROM both_ GROUP BY ALL
"""

FLAW = """
WITH main AS (
    SELECT cve_id, arg_min(maker, place) AS maker, arg_min(product, place) AS product, count(*) AS products
    FROM products GROUP BY 1
)
SELECT f.cve_id, f.published_on, k.name AS attack_name, f.description, m.maker, v.name AS maker_name, m.product,
    coalesce(m.products, 0) AS products, f.weaknesses[1] AS weakness, w.name AS weakness_name, f.severity, f.score,
    f.score_version, f.attack_vector, f.login_needed, f.user_action, f.is_automatable,
    k.cve_id IS NOT NULL AS is_exploited, k.added_on AS exploited_known_on, coalesce(k.is_ransomware, false)
        AS is_ransomware, f.has_exploit OR coalesce(f.exploitation IN ('poc', 'active'), false)
        OR k.cve_id IS NOT NULL AS has_exploit, f.has_patch, e.epss AS attack_probability,
    e.percentile AS attack_percentile, f.changed_on,
    CASE WHEN f.status IN ('Analyzed', 'Modified') THEN 'done' WHEN f.status = 'Deferred' THEN 'not planned'
        ELSE 'waiting' END AS analysis,
    'https://nvd.nist.gov/vuln/detail/' || f.cve_id AS link
FROM flaws f LEFT JOIN main m USING (cve_id) LEFT JOIN makers v ON v.maker = m.maker
LEFT JOIN weaknesses w ON w.cwe_id = f.weaknesses[1] LEFT JOIN exploited k ON k.cve_id = f.cve_id
LEFT JOIN likely e ON e.cve_id = f.cve_id
WHERE f.status <> 'Rejected'
"""

_COUNTS = """count(*) AS flaws, count(*) FILTER (severity = 'CRITICAL') AS critical,
    count(*) FILTER (severity = 'HIGH') AS high, count(*) FILTER (severity = 'MEDIUM') AS medium,
    count(*) FILTER (severity = 'LOW') AS low, count(*) FILTER (score IS NULL) AS not_scored,
    count(*) FILTER (is_exploited) AS exploited, count(*) FILTER (is_ransomware) AS ransomware"""

GOLD = {
    "dim_maker": """
SELECT m.maker, m.name, count(DISTINCT p.cve_id) AS flaws,
    count(DISTINCT p.cve_id) FILTER (f.severity = 'CRITICAL') AS critical,
    count(DISTINCT p.cve_id) FILTER (f.is_exploited) AS exploited,
    count(DISTINCT p.cve_id) FILTER (f.is_ransomware) AS ransomware,
    count(DISTINCT p.product) AS products, min(f.published_on) AS first_on, max(f.published_on) AS last_on
FROM makers m JOIN products p USING (maker) JOIN flaw f USING (cve_id) WHERE p.is_main GROUP BY 1, 2
UNION ALL BY NAME SELECT maker, name, 0 AS flaws, 0 AS critical, 0 AS exploited, 0 AS ransomware, 0 AS products
FROM makers WHERE maker NOT IN (
    SELECT p.maker FROM products p JOIN flaw f USING (cve_id) WHERE p.is_main)
""",
    "dim_weakness": """
SELECT w.cwe_id AS weakness, w.name, w.description, w.part_of, p.name AS part_of_name, count(f.cve_id) AS flaws,
    count(*) FILTER (f.is_exploited) AS exploited
FROM weaknesses w LEFT JOIN weaknesses p ON p.cwe_id = w.part_of
LEFT JOIN flaw_weakness x ON x.weakness = w.cwe_id LEFT JOIN flaw f USING (cve_id) GROUP BY ALL
""",
    "dim_flaw": "SELECT * FROM flaw",
    "fct_flaw_product": """
SELECT p.cve_id, p.maker, m.name AS maker_name, p.product, f.published_on, f.severity, f.score, f.is_exploited,
    p.maker = f.maker AND p.product = f.product AS is_first, p.is_main
FROM products p JOIN flaw f USING (cve_id) JOIN makers m ON m.maker = p.maker
""",
    "fct_flaw_weakness": """
SELECT x.cve_id, x.weakness, w.name AS weakness_name, f.published_on, f.severity, f.is_exploited
FROM flaw_weakness x JOIN flaw f USING (cve_id) JOIN weaknesses w ON w.cwe_id = x.weakness
""",
    "fct_exploited": """
SELECT k.cve_id, k.name AS attack_name, f.maker, coalesce(f.maker_name, k.maker) AS maker_name, k.product,
    k.added_on, f.published_on, k.added_on - f.published_on AS days_until_known, k.due_on,
    k.due_on - k.added_on AS days_to_repair, k.is_ransomware, k.required_action, f.severity, f.score, f.weakness,
    f.weakness_name, f.attack_probability
FROM exploited k JOIN flaw f USING (cve_id)
""",
    "fct_month": f"""
SELECT date_trunc('month', published_on)::DATE AS month, {_COUNTS},
    count(*) FILTER (analysis = 'waiting') AS waiting, count(*) FILTER (analysis = 'not planned') AS not_planned,
    count(DISTINCT maker) AS makers, last_day(max(published_on)) < $today AS is_complete
FROM flaw GROUP BY 1
""",
    "fct_maker_year": f"""
SELECT p.maker, p.maker_name, year(f.published_on)::INTEGER AS year, {_COUNTS},
    round(avg(f.score) FILTER (f.score_version LIKE '3%'), 2) AS mean_score,
    year(f.published_on) < year($today) AS is_complete
FROM (SELECT DISTINCT p.cve_id, p.maker, m.name AS maker_name FROM products p JOIN makers m USING (maker)
    WHERE p.is_main) p
JOIN flaw f USING (cve_id) GROUP BY ALL
""",
    "fct_weakness_year": f"""
SELECT x.weakness, w.name AS weakness_name, year(f.published_on)::INTEGER AS year, {_COUNTS},
    year(f.published_on) < year($today) AS is_complete
FROM flaw_weakness x JOIN flaw f USING (cve_id) JOIN weaknesses w ON w.cwe_id = x.weakness GROUP BY ALL
""",
}
