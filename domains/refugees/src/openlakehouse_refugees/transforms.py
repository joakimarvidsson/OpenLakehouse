"""SQL of the refugees pipeline (DuckDB)."""

from __future__ import annotations

STOCKS = ("refugees", "asylum_seekers", "others_in_need", "displaced_inside", "stateless", "others_of_concern")
_POPULATION = (*STOCKS, "host_community")
_SOLUTIONS = ("returned_refugees", "returned_inside", "resettled", "naturalised")
_DECISIONS = ("recognized", "other_protection", "rejected", "closed", "decisions")
FIRST_APPLICATIONS = 2006  # before, many countries did not tell new applications from later ones

_KEY = "year, origin_code AS origin_unhcr, asylum_code AS asylum_unhcr"


def _sum(columns: tuple[str, ...]) -> str:
    """A dash means that there is no figure. ``others_in_need`` is one before 2018."""
    return ", ".join(f"sum(try_cast({c} AS BIGINT))::BIGINT AS {c}" for c in columns)


def _filled(columns: tuple[str, ...], source: str) -> str:
    return ", ".join(f"coalesce({source}.{c}, 0) AS {c}" for c in columns)


# N and NR are new applications. The others are repeated ones, appeals and reviews, so the same person again.
# ``$last_complete`` is the last year whose figures are those of its end. The newest ones can be of 30 June.
SILVER_SQL = f"""
WITH population AS (
  SELECT {_KEY}, {_sum(_POPULATION)} FROM raw_population GROUP BY ALL
), solutions AS (
  SELECT {_KEY}, {_sum(_SOLUTIONS)} FROM raw_solutions GROUP BY ALL
), applications AS (
  SELECT {_KEY},
    sum(try_cast(applied AS BIGINT)) FILTER (application_type IN ('N', 'NR'))::BIGINT AS new_applications,
    sum(try_cast(applied AS BIGINT)) FILTER (application_type NOT IN ('N', 'NR'))::BIGINT AS later_applications,
    bool_or(counted = 'C') AS cases
  FROM raw_applications WHERE year::INT >= {FIRST_APPLICATIONS} GROUP BY ALL
), decided AS (
  SELECT {_KEY}, {_sum(_DECISIONS)}, bool_or(counted = 'C') AS cases FROM raw_decisions GROUP BY ALL
), keys AS (
  SELECT year, origin_unhcr, asylum_unhcr FROM population UNION SELECT year, origin_unhcr, asylum_unhcr FROM solutions
  UNION SELECT year, origin_unhcr, asylum_unhcr FROM applications
  UNION SELECT year, origin_unhcr, asylum_unhcr FROM decided
)
SELECT k.year::INT AS year, k.origin_unhcr, k.asylum_unhcr,
  o.country AS origin, o.country_code AS origin_code, o.continent AS origin_continent,
  t.country AS asylum, t.country_code AS asylum_code, t.continent AS asylum_continent,
  CASE WHEN k.year::INT <= $last_complete THEN make_date(k.year::INT, 12, 31)
       ELSE make_date(k.year::INT, 6, 30) END AS as_of_date,
  k.year::INT <= $last_complete AS is_complete,
  {_filled(("refugees", "asylum_seekers"), "p")},
  CASE WHEN k.year::INT >= 2018 THEN coalesce(p.others_in_need, 0) END AS others_in_need,
  {_filled(("displaced_inside", "stateless", "others_of_concern", "host_community"), "p")},
  {_filled(_SOLUTIONS, "s")},
  CASE WHEN k.year::INT >= {FIRST_APPLICATIONS} THEN coalesce(a.new_applications, 0) END AS new_applications,
  CASE WHEN k.year::INT >= {FIRST_APPLICATIONS} THEN coalesce(a.later_applications, 0) END AS later_applications,
  {", ".join(f"CASE WHEN k.year::INT >= 2000 THEN coalesce(d.{c}, 0) END AS {c}" for c in _DECISIONS)},
  coalesce(a.cases, false) OR coalesce(d.cases, false) AS counts_cases
FROM keys k
LEFT JOIN countries o ON o.theirs = k.origin_unhcr
LEFT JOIN countries t ON t.theirs = k.asylum_unhcr
LEFT JOIN population p USING (year, origin_unhcr, asylum_unhcr)
LEFT JOIN solutions s USING (year, origin_unhcr, asylum_unhcr)
LEFT JOIN applications a USING (year, origin_unhcr, asylum_unhcr)
LEFT JOIN decided d USING (year, origin_unhcr, asylum_unhcr)
ORDER BY year, origin, asylum
"""  # noqa: S608

_FLED = "refugees + asylum_seekers + coalesce(others_in_need, 0)"
_RATE = (
    "round(100.0 * sum(recognized + other_protection) / nullif(sum(recognized + other_protection + rejected), 0), 1)"
)

# People displaced or stateless inside a country are in the figures of that country.
PAIR_SQL = f"""
SELECT year, as_of_date, is_complete, origin_code, origin, asylum_code, asylum, ({_FLED})::BIGINT AS people_fled,
  refugees, asylum_seekers, others_in_need, returned_refugees, resettled, naturalised,
  new_applications, later_applications, recognized, other_protection, rejected, closed, decisions,
  CASE WHEN recognized + other_protection + rejected >= 100
       THEN round(100.0 * (recognized + other_protection) / (recognized + other_protection + rejected), 1)
  END AS protection_rate_pct, counts_cases
FROM pairs
WHERE {_FLED} + returned_refugees + resettled + naturalised + coalesce(new_applications, 0)
  + coalesce(later_applications, 0) + coalesce(decisions, 0) > 0
ORDER BY year, origin, asylum
"""  # noqa: S608

COUNTRY_SQL = f"""
WITH left_ AS (
  SELECT origin_code AS country_code, year, sum({_FLED}) AS fled_from, sum(refugees) AS refugees_from,
    sum(asylum_seekers) AS asylum_seekers_from, sum(others_in_need) AS others_in_need_from,
    sum(displaced_inside) AS displaced_inside, sum(returned_refugees) AS returned_refugees,
    sum(returned_inside) AS returned_inside, sum(new_applications) AS new_applications_from,
    arg_max(asylum, {_FLED}) FILTER ({_FLED} > 0 AND asylum_code IS NOT NULL) AS main_asylum
  FROM pairs WHERE origin_code IS NOT NULL GROUP BY 1, 2
), came AS (
  SELECT asylum_code AS country_code, year, sum({_FLED}) AS hosted, sum(refugees) AS refugees_hosted,
    sum(asylum_seekers) AS asylum_seekers_hosted, sum(others_in_need) AS others_in_need_hosted,
    sum(stateless) AS stateless, sum(resettled) AS resettled_here, sum(naturalised) AS naturalised_here,
    sum(new_applications) AS new_applications_here, sum(decisions) AS decisions_here,
    {_RATE} AS protection_rate_pct,
    arg_max(origin, {_FLED}) FILTER ({_FLED} > 0 AND origin_code IS NOT NULL) AS main_origin
  FROM pairs WHERE asylum_code IS NOT NULL GROUP BY 1, 2
), years AS (SELECT DISTINCT year, as_of_date, is_complete FROM pairs),
joined AS (
  SELECT country_code, year, coalesce(fled_from, 0) AS fled_from, coalesce(hosted, 0) AS hosted,
    left_.* EXCLUDE (country_code, year, fled_from), came.* EXCLUDE (country_code, year, hosted)
  FROM left_ FULL JOIN came USING (country_code, year)
), named AS (
  SELECT country_code, any_value(country) AS country, any_value(continent) AS continent
  FROM countries WHERE country_code IS NOT NULL GROUP BY 1
)
SELECT j.country_code, j.year, n.country, n.continent, y.as_of_date, y.is_complete,
  j.fled_from::BIGINT AS fled_from,
  {", ".join(f"coalesce(j.{c}, 0)::BIGINT AS {c}" for c in ("refugees_from", "asylum_seekers_from"))},
  CASE WHEN j.year >= 2018 THEN coalesce(j.others_in_need_from, 0) END::BIGINT AS others_in_need_from,
  (j.fled_from - coalesce(b.fled_from, 0))::BIGINT AS fled_from_change_1y, j.main_asylum,
  coalesce(j.displaced_inside, 0)::BIGINT AS displaced_inside,
  j.hosted::BIGINT AS hosted,
  {", ".join(f"coalesce(j.{c}, 0)::BIGINT AS {c}" for c in ("refugees_hosted", "asylum_seekers_hosted"))},
  CASE WHEN j.year >= 2018 THEN coalesce(j.others_in_need_hosted, 0) END::BIGINT AS others_in_need_hosted,
  (j.hosted - coalesce(b.hosted, 0))::BIGINT AS hosted_change_1y, j.main_origin,
  coalesce(j.stateless, 0)::BIGINT AS stateless,
  {", ".join(f"coalesce(j.{c}, 0)::BIGINT AS {c}" for c in ("returned_refugees", "returned_inside"))},
  {", ".join(f"coalesce(j.{c}, 0)::BIGINT AS {c}" for c in ("resettled_here", "naturalised_here"))},
  CASE WHEN j.year >= {FIRST_APPLICATIONS} THEN coalesce(j.new_applications_from, 0) END::BIGINT
    AS new_applications_from,
  CASE WHEN j.year >= {FIRST_APPLICATIONS} THEN coalesce(j.new_applications_here, 0) END::BIGINT
    AS new_applications_here,
  CASE WHEN j.year >= 2000 THEN coalesce(j.decisions_here, 0) END::BIGINT AS decisions_here, j.protection_rate_pct
FROM joined j JOIN years y USING (year) JOIN named n USING (country_code)
LEFT JOIN joined b ON b.country_code = j.country_code AND b.year = j.year - 1
ORDER BY 1, 2
"""  # noqa: S608
