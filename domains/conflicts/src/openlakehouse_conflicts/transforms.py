"""SQL of the conflicts pipeline (DuckDB)."""

from __future__ import annotations

KINDS = {
    "1": "war with a government",
    "2": "between armed groups",
    "3": "against civilians",
}
_KIND = " ".join(f"WHEN '{code}' THEN '{words}'" for code, words in KINDS.items())


def _named(column: str) -> str:
    """The monthly files write XXX and the number of the country for a party that is not known yet."""
    return f"regexp_replace(trim({column}), 'XXX[0-9]+', 'Not known', 'g')"


# UCDP counts an event under the state of that time, so South Sudan before 2011 is Sudan, and Gaza and the West Bank are
# Israel. The location table has them as places of their own, and ``provinces`` says which provinces they are.
#
# A monthly file has events that are also in another one, and the newest counts. Events of a year that is checked in
# full come from the large file only.
SILVER_SQL = f"""
WITH typed AS (
  SELECT try_cast(id AS BIGINT) AS event_id, try_cast(year AS INTEGER) AS year,
    try_cast(date_start AS TIMESTAMP)::DATE AS date_start, try_cast(date_end AS TIMESTAMP)::DATE AS date_end,
    CASE type_of_violence {_KIND} END AS kind, try_cast(conflict_new_id AS INTEGER) AS conflict_id,
    trim(conflict_name) AS conflict, try_cast(dyad_new_id AS INTEGER) AS parties_id, {_named("dyad_name")} AS parties,
    {_named("side_a")} AS side_a, {_named("side_b")} AS side_b, country AS theirs, region,
    nullif(trim(adm_1), '') AS province, nullif(trim(adm_2), '') AS district,
    nullif(trim(where_description), '') AS place, try_cast(latitude AS DOUBLE) AS latitude,
    try_cast(longitude AS DOUBLE) AS longitude, where_prec IN ('1', '2') AS is_place_known,
    try_cast(best AS INTEGER) AS deaths, try_cast(low AS INTEGER) AS deaths_low,
    try_cast(high AS INTEGER) AS deaths_high,
    try_cast(deaths_a AS INTEGER) AS deaths_side_a, try_cast(deaths_b AS INTEGER) AS deaths_side_b,
    try_cast(deaths_civilians AS INTEGER) AS deaths_civilians, try_cast(deaths_unknown AS INTEGER) AS deaths_unknown,
    try_cast(number_of_sources AS INTEGER) AS sources, rank > 0 AS is_preliminary, rank
  FROM raw
), kept AS (
  SELECT * FROM typed WHERE rank = 0 OR year > (SELECT max(year) FROM typed WHERE rank = 0)
  QUALIFY row_number() OVER (PARTITION BY event_id ORDER BY rank) = 1
)
SELECT k.* EXCLUDE (rank, theirs), k.theirs AS country_at_source,
  coalesce(p.country, c.country, k.theirs) AS country, coalesce(p.country_code, c.country_code) AS country_code
FROM kept k LEFT JOIN countries c USING (theirs)
LEFT JOIN provinces p ON p.theirs = k.theirs AND p.province = k.province ORDER BY date_start, event_id
"""  # noqa: S608

EVENT_SQL = "SELECT * EXCLUDE (_batch_id, _ingested_at) FROM events ORDER BY date_start, event_id"

_SUMS = """count(*) AS events, sum(deaths)::BIGINT AS deaths, sum(deaths_low)::BIGINT AS deaths_low,
  sum(deaths_high)::BIGINT AS deaths_high, sum(deaths_civilians)::BIGINT AS deaths_civilians,
  bool_or(is_preliminary) AS is_preliminary"""

COUNTRY_YEAR_SQL = f"""
SELECT country_code, country, region, year, kind, {_SUMS}
FROM events GROUP BY ALL ORDER BY country_code, year, kind
"""  # noqa: S608

PARTIES_YEAR_SQL = f"""
SELECT parties_id, year, any_value(parties ORDER BY event_id DESC) AS parties, {_SUMS}
FROM events GROUP BY parties_id, year ORDER BY 1, 2
"""  # noqa: S608

# The name of the last event, because a name can change.
PARTIES_SQL = """
SELECT parties_id, arg_max(parties, (date_start, event_id)) AS parties,
  arg_max(conflict, (date_start, event_id)) AS conflict, arg_max(kind, (date_start, event_id)) AS kind,
  arg_max(side_a, (date_start, event_id)) AS side_a, arg_max(side_b, (date_start, event_id)) AS side_b,
  arg_max(country, n) AS country, min(date_start) AS first_event, max(date_end) AS last_event,
  count(*) AS events, sum(deaths)::BIGINT AS deaths
FROM (SELECT *, count(*) OVER (PARTITION BY parties_id, country) AS n FROM events)
GROUP BY parties_id ORDER BY 1
"""
