"""SQL of the borders pipeline. It runs in DuckDB on ``raw`` (Bronze), ``states``, ``borders`` and ``measures``
(names.py)."""

from __future__ import annotations

from .names import MEASURES, PEOPLE

TYPED_SQL = """
SELECT r.port_code, r.date::TIMESTAMP::DATE AS month, r.measure, r.port_name, coalesce(p.state, r.state) AS state,
       r.border, try_cast(r.value AS BIGINT) AS crossings, try_cast(r.latitude AS DOUBLE) AS latitude,
       try_cast(r.longitude AS DOUBLE) AS longitude
FROM raw r LEFT JOIN state_of_port p USING (port_code)"""

_WIDE = ", ".join(f"sum(crossings) FILTER (measure = '{m.source}')::BIGINT AS {m.column}" for m in MEASURES)
_PEOPLE = ", ".join(f"'{m.source}'" for m in PEOPLE)
#: All counts of a group of rows of ``typed``
COUNTS = f"sum(crossings) FILTER (measure IN ({_PEOPLE}))::BIGINT AS people, {_WIDE}"


def change(column: str, before: str = "b", now: str = "n") -> str:
    return f"100 * ({now}.{column} / nullif({before}.{column}, 0) - 1)"


PORT_SQL = """
CREATE TABLE ports AS
WITH p AS (
    SELECT port_code, arg_max(port_name, month) AS port_name, arg_max(state, month) AS state,
           arg_max(border, month) AS border, arg_max(latitude, month) AS latitude,
           arg_max(longitude, month) AS longitude, min(month) FILTER (crossings > 0) AS first_month,
           max(month) FILTER (crossings > 0) AS last_month
    FROM typed GROUP BY 1
)
SELECT port_code, port_name || ', ' || p.state AS port, port_name, s.state_code, p.state, b.country_code, b.country,
       latitude, longitude, first_month, last_month,
       coalesce(last_month > (SELECT max(month) FROM typed) - INTERVAL 12 MONTH, false) AS is_open
FROM p LEFT JOIN states s USING (state) JOIN borders b USING (border)"""

PORT_MONTH_SQL = f"""
WITH m AS (SELECT port_code, month, {COUNTS} FROM typed WHERE crossings IS NOT NULL GROUP BY ALL)
SELECT n.port_code, n.month, year(n.month)::INT AS year, p.port, p.state_code, p.country_code, p.country,
       n.* EXCLUDE (port_code, month), {change("people")} AS people_change_1y_pct,
       {change("trucks")} AS trucks_change_1y_pct
FROM m n JOIN ports p USING (port_code)
LEFT JOIN m b ON b.port_code = n.port_code AND b.month = n.month - INTERVAL 1 YEAR
ORDER BY 1, 2"""  # noqa: S608

BORDER_MONTH_SQL = f"""
WITH m AS (
    SELECT country_code, country, month, {COUNTS}, count(DISTINCT port_code) FILTER (crossings > 0) AS ports
    FROM typed JOIN borders USING (border) GROUP BY ALL
)
SELECT n.country_code, n.month, year(n.month)::INT AS year, n.country,
       n.* EXCLUDE (country_code, country, month),
       {change("people")} AS people_change_1y_pct, {change("trucks")} AS trucks_change_1y_pct,
       n.month = max(n.month) OVER () AS is_newest
FROM m n LEFT JOIN m b ON b.country_code = n.country_code AND b.month = n.month - INTERVAL 1 YEAR
ORDER BY 1, 2"""  # noqa: S608

# A year that is not over is compared with the same months of the year before, and of 2019.
BORDER_YEAR_SQL = f"""
WITH t AS (SELECT country_code, country, year(month) AS year, month(month) AS m, measure, crossings
           FROM typed JOIN borders USING (border)),
last AS (SELECT year, max(m) AS months FROM t GROUP BY 1),
of AS (SELECT DISTINCT l.year, l.months, o.year AS other
       FROM last l JOIN last o ON o.year IN (l.year, l.year - 1, 2019)),
s AS (SELECT country_code, country, of.year, of.months, of.other, {COUNTS}
      FROM of JOIN t ON t.year = of.other AND t.m <= of.months GROUP BY ALL)
SELECT n.country_code, n.year::INT AS year, n.country, n.months::INT AS months, n.months = 12 AS is_complete,
       n.* EXCLUDE (country_code, country, year, months, other),
       {change("people")} AS people_change_1y_pct, {change("trucks")} AS trucks_change_1y_pct,
       {change("people", "o")} AS people_vs_2019_pct, {change("trucks", "o")} AS trucks_vs_2019_pct
FROM s n
LEFT JOIN s b ON b.country_code = n.country_code AND b.year = n.year AND b.other = n.year - 1
LEFT JOIN s o ON o.country_code = n.country_code AND o.year = n.year AND o.other = 2019
WHERE n.other = n.year ORDER BY 1, 2"""  # noqa: S608

SUMMARY_SQL = f"""
WITH until AS (SELECT max(month) AS month FROM typed),
s AS (
    SELECT port_code, t.month > u.month - INTERVAL 12 MONTH AS now, {COUNTS}
    FROM typed t, until u WHERE t.month > u.month - INTERVAL 24 MONTH AND crossings IS NOT NULL GROUP BY ALL
),
years AS (
    SELECT port_code, year(month) AS year, sum(crossings) FILTER (measure IN ({_PEOPLE})) AS people
    FROM typed GROUP BY ALL
),
best AS (SELECT port_code, arg_max(year, people)::INT AS busiest_year, max(people)::BIGINT AS people_in_busiest_year
         FROM years GROUP BY 1)
SELECT p.port_code, p.port, p.state_code, p.state, p.country_code, p.country, u.month AS until_month,
       n.* EXCLUDE (port_code, now),
       {change("people")} AS people_change_1y_pct, {change("trucks")} AS trucks_change_1y_pct,
       100 * n.people / nullif(sum(n.people) OVER (PARTITION BY p.country_code), 0) AS share_of_border_pct,
       100 * n.trucks / nullif(sum(n.trucks) OVER (PARTITION BY p.country_code), 0) AS share_of_border_trucks_pct,
       rank() OVER (ORDER BY n.people DESC NULLS LAST)::INT AS rank_people,
       CASE WHEN n.trucks > 0 THEN rank() OVER (ORDER BY n.trucks DESC NULLS LAST)::INT END AS rank_trucks,
       y.busiest_year, y.people_in_busiest_year, p.latitude, p.longitude
FROM ports p CROSS JOIN until u JOIN s n ON n.port_code = p.port_code AND n.now
LEFT JOIN s b ON b.port_code = p.port_code AND NOT b.now LEFT JOIN best y ON y.port_code = p.port_code
WHERE p.is_open ORDER BY rank_people, 1"""  # noqa: S608
