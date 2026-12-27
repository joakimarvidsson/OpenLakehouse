"""SQL of the regulations pipeline. It runs on DuckDB."""

from __future__ import annotations

# Kind of document: title and what it is
KINDS: dict[str, tuple[str, str]] = {
    "rule": ("Rule", "A rule of an agency with the force of law, also when it changes or corrects an earlier one"),
    "proposed_rule": ("Proposed rule", "What an agency plans, so that people can say what they think of it"),
    "notice": ("Notice", "Meetings, permits, applications and other news of agencies. Only counted here"),
    "presidential": ("Presidential document", "Everything that a president signed, all kinds together"),
    "executive_order": ("Executive order", "An order of the president to the government, with a number"),
    "proclamation": ("Proclamation", "Tells the public something, such as a day of remembrance or a tariff"),
    "memorandum": ("Memorandum", "A task of the president for an agency, without a number"),
    "determination": ("Determination", "A finding that a law asks the president for, often about other countries"),
    "presidential_notice": ("Notice of the president", "Mostly that a national emergency goes on for another year"),
    "other_presidential": ("Other document of the president", "Annexes, letters and what has no kind"),
}
PRESIDENTIAL = [k for k in KINDS if k not in ("rule", "proposed_rule", "notice", "presidential")]


def _clean(expression: str) -> str:
    return f"nullif(trim(regexp_replace({expression}, '\\s+', ' ', 'g')), '')"


# C1-2026-12345 corrects 2026-12345, and R1-2026-12345 prints it again.
DOCUMENTS_SQL = f"""
WITH parsed AS (
    SELECT DISTINCT ON (document_number, published_on) document->>'document_number' AS document_number,
        CAST(document->>'publication_date' AS DATE) AS published_on, document
    FROM raw_documents ORDER BY document_number, published_on, part
), told AS (
    SELECT *,
        regexp_matches(document_number, '^[A-Z][0-9]+-') AND NOT regexp_matches(document_number, '^E[0-9]+-')
            AS is_correction,
        document->>'executive_order_number' AS order_number, document->>'type' AS type, document->>'subtype' AS subtype
    FROM parsed
)
SELECT
    -- One number was given twice, in 1994.
    CASE WHEN row_number() OVER (PARTITION BY document_number ORDER BY published_on) = 1 THEN document_number
        ELSE document_number || ' ' || published_on END AS document_id,
    CASE
        WHEN type = 'Rule' THEN 'rule'
        WHEN type = 'Proposed Rule' THEN 'proposed_rule'
        WHEN type <> 'Presidential Document' THEN type
        WHEN subtype = 'Executive Order' AND order_number IS NOT NULL THEN 'executive_order'
        WHEN subtype = 'Proclamation' THEN 'proclamation'
        WHEN subtype = 'Memorandum' THEN 'memorandum'
        WHEN subtype = 'Determination' THEN 'determination'
        WHEN subtype = 'Notice' THEN 'presidential_notice'
        ELSE 'other_presidential' END AS kind,
    {_clean("document->>'title'")} AS title,
    {_clean("document->>'abstract'")} AS abstract,
    {_clean("document->>'action'")} AS action,
    published_on,
    CAST(document->>'effective_on' AS DATE) AS effective_on,
    CAST(document->>'comments_close_on' AS DATE) AS comments_close_on,
    CAST(document->>'signing_date' AS DATE) AS signed_on,
    CAST(document->>'significant' AS BOOLEAN) AS is_significant,
    is_correction,
    document->'president'->>'name' AS president,
    CAST(order_number AS INTEGER) AS executive_order,
    -- One document ends 43,002 pages before it begins, in the source.
    CASE WHEN CAST(document->>'page_length' AS INTEGER) > 0 THEN CAST(document->>'page_length' AS INTEGER) END AS pages,
    document->>'citation' AS citation,
    array_to_string(CAST(document->'topics' AS VARCHAR[]), '; ') AS topics,
    document->>'html_url' AS url,
    CAST(document->'$.agencies[*].id' AS BIGINT[]) AS agencies  -- some have only a name
FROM told
"""

AGENCIES_SQL = f"""
SELECT CAST(agency->>'id' AS VARCHAR) AS agency_id, {_clean("agency->>'name'")} AS agency,
    {_clean("agency->>'short_name'")} AS short_name, agency->>'parent_id' AS parent_id,
    {_clean("agency->>'description'")} AS description, agency->>'url' AS url
FROM raw_agencies
"""

# An agency with all that it is a part of, itself included, from the bottom up.
_ABOVE = """
WITH RECURSIVE above AS (
    SELECT agency_id, agency_id AS above_id, 0 AS steps FROM {agencies}
    UNION ALL
    SELECT above.agency_id, a.parent_id, above.steps + 1 FROM above
    JOIN {agencies} a ON a.agency_id = above.above_id
    WHERE a.parent_id IN (SELECT agency_id FROM {agencies}) AND above.steps < 9
), top AS (SELECT agency_id, arg_max(above_id, steps) AS department_id FROM above GROUP BY 1)
"""

AGENCY_SQL = f"""{_ABOVE}
SELECT a.agency_id, a.agency, a.short_name, top.department_id, d.agency AS department, a.description, a.url
FROM {{agencies}} a JOIN top USING (agency_id) JOIN {{agencies}} d ON d.agency_id = top.department_id
"""

PRESIDENT_SQL = """
SELECT president, min(published_on) AS first_document_on, max(published_on) AS last_document_on,
    count(DISTINCT executive_order) AS executive_orders, min(executive_order) AS first_order,
    max(executive_order) AS last_order
FROM {documents} WHERE president IS NOT NULL AND kind NOT IN ('rule', 'proposed_rule') GROUP BY 1
"""

# The agencies stand from the large to the small one: a department first, then its office.
DOCUMENT_SQL = f"""{_ABOVE}, named AS (
    SELECT d.document_id, string_agg(a.agency, ', ' ORDER BY i) AS agency,
        arg_min(top.department_id, i) AS department_id
    FROM (SELECT document_id, unnest(agencies)::VARCHAR AS agency_id, generate_subscripts(agencies, 1) AS i
        FROM {{documents}}) d
    JOIN {{agencies}} a USING (agency_id) JOIN top USING (agency_id) GROUP BY 1
)
SELECT d.document_id, d.kind, d.title, d.abstract, d.action, n.agency, n.department_id, a.agency AS department,
    d.published_on, d.effective_on, d.comments_close_on, d.signed_on, d.is_significant, d.is_correction, d.president,
    d.executive_order, d.pages, d.topics, d.citation, d.url
FROM {{documents}} d LEFT JOIN named n USING (document_id) LEFT JOIN {{agencies}} a ON a.agency_id = n.department_id
"""

_BRIDGE = f"""{_ABOVE}, bridge AS (
    SELECT DISTINCT d.document_id, above.above_id AS agency_id
    FROM (SELECT document_id, unnest(agencies)::VARCHAR AS agency_id FROM {{documents}}) d
    JOIN above USING (agency_id)
)
"""

DOCUMENT_AGENCY_SQL = f"""{_BRIDGE}
SELECT b.document_id, b.agency_id, a.agency, d.kind, d.published_on
FROM bridge b JOIN {{agencies}} a USING (agency_id) JOIN {{documents}} d USING (document_id)
"""

AGENCY_YEAR_SQL = f"""{_BRIDGE}
SELECT b.agency_id, year(d.published_on)::INTEGER AS year, any_value(a.agency) AS agency,
    count(*) FILTER (d.kind = 'rule') AS rules,
    count(*) FILTER (d.kind = 'proposed_rule') AS proposed_rules,
    count(*) FILTER (d.kind = 'rule' AND d.is_significant) AS significant_rules,
    coalesce(sum(d.pages) FILTER (d.kind = 'rule'), 0)::BIGINT AS rule_pages,
    year(d.published_on) < year($today) AS is_complete
FROM bridge b JOIN {{agencies}} a USING (agency_id) JOIN {{documents}} d USING (document_id)
WHERE d.kind IN ('rule', 'proposed_rule') AND NOT d.is_correction
GROUP BY b.agency_id, year(d.published_on)
"""

MONTH_SQL = """
SELECT month, kind, documents,
    CASE WHEN count(*) OVER w = 12 THEN sum(documents) OVER w END::BIGINT AS documents_12_months,
    month < date_trunc('month', $today) AS is_complete
FROM {counts} WINDOW w AS (PARTITION BY kind ORDER BY month ROWS BETWEEN 11 PRECEDING AND CURRENT ROW)
"""

PRESIDENT_YEAR_SQL = """
SELECT president, year(published_on)::INTEGER AS year,
    count(DISTINCT executive_order) AS executive_orders,
    count(*) FILTER (kind = 'proclamation') AS proclamations,
    count(*) FILTER (kind = 'memorandum') AS memoranda,
    count(*) FILTER (kind = 'determination') AS determinations,
    count(*) FILTER (kind IN ('presidential_notice', 'other_presidential')) AS other_documents,
    year(published_on) < year($today) AS is_complete
FROM {documents}
WHERE president IS NOT NULL AND kind NOT IN ('rule', 'proposed_rule') AND NOT is_correction
GROUP BY president, year(published_on)
"""
