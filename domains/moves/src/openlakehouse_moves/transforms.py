"""SQL of the moves pipeline, and the groups that the source makes of people."""

from __future__ import annotations

AGES = ("under 26", "26 to 34", "35 to 44", "45 to 54", "55 to 64", "65 and over")
INCOMES = (
    "under 10,000",
    "10,000 to 25,000",
    "25,000 to 50,000",
    "50,000 to 75,000",
    "75,000 to 100,000",
    "100,000 to 200,000",
    "200,000 and more",
)
LOSS = "zero or loss"
STATES = {
    f"{number:02}": code
    for number, code in zip(
        range(1, 57),
        "AL AK - AZ AR CA - CO CT DE DC FL GA - HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
        "ND OH OK OR PA - RI SC SD TN TX UT VT VA - WA WV WI WY".split(),
        strict=True,
    )
    if code != "-"
}
STAYED, PAIR, USA, HOME_STATE, OTHER_STATES, ABROAD = (
    "stayed",
    "one place",
    "all of the USA",
    "same state",
    "other states",
    "abroad",
)
FEW = "too few to name"  # places with fewer than 20 returns


def _case(of: str, pairs: dict[str, str]) -> str:
    return f"CASE {of} " + " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in pairs.items()) + " END"


_STATE, _OTHER_STATE = _case("state", STATES), _case("other_state", STATES)
# -1 stands for a number that is not told, to protect people.
_FIGURES = """CASE WHEN returns::BIGINT >= 0 THEN returns::BIGINT END AS returns,
           CASE WHEN returns::BIGINT >= 0 THEN people::BIGINT END AS people,
           CASE WHEN returns::BIGINT >= 0 THEN 1000 * income::BIGINT END AS income_usd"""

COUNTY_FLOWS_SQL = f"""
WITH padded AS (
    SELECT * REPLACE (lpad(state, 2, '0') AS state, lpad(county, 3, '0') AS county,
                      lpad(other_state, 2, '0') AS other_state, lpad(other_county, 3, '0') AS other_county)
    FROM raw
)
SELECT part::INT AS year, '{{way}}' AS way, state || county AS county_code, {_STATE} AS state_code,
       CASE WHEN other_state || other_county = state || county THEN '{STAYED}'
            WHEN {_OTHER_STATE} IS NOT NULL THEN '{PAIR}'
            ELSE CASE other_state || other_county
                 WHEN '97000' THEN '{USA}' WHEN '97001' THEN '{HOME_STATE}' WHEN '97003' THEN '{OTHER_STATES}'
                 WHEN '98000' THEN '{ABROAD}' WHEN '58000' THEN '{FEW}, same state'
                 WHEN '59000' THEN '{FEW}, other states' END END AS other,
       CASE WHEN {_OTHER_STATE} IS NOT NULL THEN other_state || other_county END AS other_county_code,
       {_OTHER_STATE} AS other_state_code, other_name, {_FIGURES}
FROM padded
-- Without the totals of a state, sums over the USA and abroad, the countries, and regions of places with few returns.
WHERE county <> '000' AND other_state NOT IN ('57', '96')
  AND other_state || other_county NOT IN ('59001', '59003', '59005', '59007')
-- The source has some rows twice.
QUALIFY row_number() OVER (PARTITION BY state, county, other_state, other_county ORDER BY returns DESC) = 1
ORDER BY county_code, other_county_code"""  # noqa: S608

STATE_FLOWS_SQL = f"""
WITH padded AS (
    SELECT * REPLACE (lpad(state, 2, '0') AS state, lpad(other_state, 2, '0') AS other_state) FROM raw
)
SELECT part::INT AS year, '{{way}}' AS way, {_STATE} AS state_code,
       CASE WHEN other_state = state THEN '{STAYED}'
            WHEN {_OTHER_STATE} IS NOT NULL THEN '{PAIR}'
            WHEN other_state = '97' AND other_name ILIKE '%same state' THEN '{HOME_STATE}'
            WHEN other_state = '97' THEN '{OTHER_STATES}'
            WHEN other_state = '98' THEN '{ABROAD}' END AS other,
       {_OTHER_STATE} AS other_state_code, other_name, {_FIGURES}
FROM padded
-- Without sums over the USA and abroad, and foreign places, of which the source names one in one year.
WHERE other_state NOT IN ('57', '72', '96')
ORDER BY state_code, other_state_code"""  # noqa: S608

_AGE = "CASE right(figure, 1) " + " ".join(f"WHEN '{i}' THEN '{a}'" for i, a in enumerate(AGES, 1)) + " END"
_INCOME = "CASE income_class " + " ".join(f"WHEN '{i}' THEN '{a}'" for i, a in enumerate(INCOMES, 1)) + " END"
# With the totals of the source, where the age or the income is empty, to compare our sums with them.
GROUPS_SQL = f"""
WITH named AS (
    SELECT part::INT AS year, {_STATE.replace("CASE state", "CASE lpad(state, 2, '0')")} AS state_code, state_name,
           income_class::INT AS income_rank, right(figure, 1)::INT AS age_rank,
           {_INCOME} AS income_group, {_AGE} AS age_group,
           regexp_extract(figure, '^([a-z]+)_', 1) AS who, regexp_extract(figure, '_(.*)_[0-9]$', 1) AS what,
           amount::BIGINT AS amount
    FROM raw
)
SELECT year, state_code, any_value(state_name) AS state, income_rank, age_rank,
       any_value(income_group) AS income_group, any_value(age_group) AS age_group,
       CASE who WHEN 'total' THEN 'all' WHEN 'nonmig' THEN '{STAYED}' WHEN 'samest' THEN 'moved within the state'
                WHEN 'inflow' THEN 'came' WHEN 'outflow' THEN 'left' END AS who,
       max(amount) FILTER (what = 'n1') AS returns, max(amount) FILTER (what = 'n2') AS people,
       1000 * max(amount) FILTER (what = 'y1_agi') AS income_before_usd,
       1000 * max(amount) FILTER (what = 'y2_agi') AS income_usd
FROM named GROUP BY year, state_code, income_rank, age_rank, named.who
ORDER BY state_code, who, income_rank, age_rank"""  # noqa: S608

_CLASSES = {str(i): name for i, name in enumerate((LOSS, *INCOMES), 1)}
_DOLLARS = "income wages business unemployment social_security".split()
COUNTY_INCOMES_SQL = f"""
WITH padded AS (
    SELECT * REPLACE (lpad(state, 2, '0') AS state, lpad(county, 3, '0') AS county) FROM raw
)
SELECT part::INT AS year, state || county AS county_code, {_STATE} AS state_code, name,
       income_class::INT - 1 AS income_rank, {_case("income_class", _CLASSES)} AS income_group,
       round(returns::DOUBLE)::BIGINT AS returns, round(people::DOUBLE)::BIGINT AS people,
       {", ".join(f"(1000 * round({c}::DOUBLE))::BIGINT AS {c}_usd" for c in _DOLLARS)},
       (1000 * round(interest::DOUBLE + dividends::DOUBLE + capital_gains::DOUBLE))::BIGINT AS investments_usd
FROM padded
-- The source has a row twice.
QUALIFY row_number() OVER (PARTITION BY state, county, income_class ORDER BY returns::DOUBLE DESC) = 1
ORDER BY county_code, income_rank"""  # noqa: S608

# ---------------------------------------------------------------------------------------------- Gold
PAIRS_SQL = f"""
SELECT year, other_{{place}}_code AS from_{{place}}, {{place}}_code AS to_{{place}}, {{states}} returns, people, income_usd
FROM {{flows}} WHERE way = 'came' AND other = '{PAIR}' AND returns IS NOT NULL ORDER BY 1, 2, 3"""  # noqa: E501, S608


def _of(way: str, other: str, what: str) -> str:
    return f"max({what}) FILTER (way = '{way}' AND other = '{other}')"


def places(place: str, flows: str) -> str:
    """Who came, left and stayed, for each place and year. Moves to and from abroad are not in the balance."""
    where = USA if place == "county" else OTHER_STATES
    more = {
        "county": f"{_of('came', OTHER_STATES, 'people')} AS came_from_other_states,\n"
        f"{_of('left', OTHER_STATES, 'people')} AS left_to_other_states,",
        "state": f"{_of('came', HOME_STATE, 'people')} AS moved_within_state,",
    }[place]
    return f"""
WITH sums AS (
    SELECT {place}_code, year, any_value(state_code) AS state_code,
           {_of("came", STAYED, "people")} AS stayed_people, {more}
           {_of("came", where, "people")} AS came_people, {_of("left", where, "people")} AS left_people,
           {_of("came", ABROAD, "people")} AS came_from_abroad, {_of("left", ABROAD, "people")} AS left_for_abroad,
           {_of("came", where, "income_usd")} AS came_income_usd, {_of("left", where, "income_usd")} AS left_income_usd,
           {_of("came", where, "returns")} AS came_returns, {_of("left", where, "returns")} AS left_returns,
           {_of("came", STAYED, "income_usd")} AS stayed_income_usd, {_of("came", STAYED, "returns")} AS stayed_returns
    FROM {flows} GROUP BY ALL
)
SELECT *, came_people - left_people AS net_people,
       round(100.0 * (came_people - left_people)
             / nullif(stayed_people + left_people{" + coalesce(moved_within_state, 0)" if place == "state" else ""}, 0), 2) AS net_pct,
       came_income_usd - left_income_usd AS net_income_usd,
       round(came_income_usd / nullif(came_returns, 0))::BIGINT AS came_income_per_return,
       round(left_income_usd / nullif(left_returns, 0))::BIGINT AS left_income_per_return,
       round(stayed_income_usd / nullif(stayed_returns, 0))::BIGINT AS stayed_income_per_return
FROM sums ORDER BY {place}_code, year"""  # noqa: E501, S608


def _group(who: str, what: str) -> str:
    return f"coalesce(max({what}) FILTER (who = '{who}'), 0)"


GROUP_YEAR_SQL = f"""
WITH sums AS (
    SELECT state_code, year, age_group, income_group, any_value(income_rank) AS income_rank,
           {_group("came", "returns")} AS came_returns, {_group("left", "returns")} AS left_returns,
           {_group("came", "people")} AS came_people, {_group("left", "people")} AS left_people,
           {_group("came", "income_usd")} AS came_income_usd, {_group("left", "income_usd")} AS left_income_usd,
           {_group("moved within the state", "people")} AS moved_within_state,
           {_group(STAYED, "people")} AS stayed_people
    FROM {{groups}} WHERE age_rank > 0 AND income_rank > 0 GROUP BY 1, 2, 3, 4
)
SELECT *, came_people - left_people AS net_people FROM sums ORDER BY state_code, year, income_rank, age_group"""  # noqa: S608

INCOME_CLASS_SQL = "SELECT * EXCLUDE (name) FROM {incomes} WHERE returns > 0 ORDER BY county_code, year, income_rank"
INCOME_YEAR_SQL = f"""
SELECT county_code, year, any_value(state_code) AS state_code, sum(returns)::BIGINT AS returns,
       sum(people)::BIGINT AS people, sum(income_usd)::BIGINT AS income_usd,
       round(sum(income_usd) / sum(returns))::BIGINT AS income_per_return, sum(wages_usd)::BIGINT AS wages_usd,
       sum(business_usd)::BIGINT AS business_usd, sum(investments_usd)::BIGINT AS investments_usd,
       sum(social_security_usd)::BIGINT AS social_security_usd, sum(unemployment_usd)::BIGINT AS unemployment_usd,
       coalesce(sum(returns) FILTER (income_group = '{INCOMES[-1]}'), 0)::BIGINT AS returns_from_200k,
       round(100.0 * coalesce(sum(returns) FILTER (income_group = '{INCOMES[-1]}'), 0) / sum(returns), 2) AS from_200k_pct
FROM {{incomes}} GROUP BY 1, 2 HAVING sum(returns) > 0 ORDER BY 1, 2"""  # noqa: E501, S608

# Every county that is on one side of a move. The source cuts the names of Connecticut's planning regions.
COUNTY_SQL = f"""
WITH named AS (
    SELECT other_county_code AS county_code, any_value(other_state_code) AS state_code,
           min(year) AS first_year, max(year) AS last_year,
           arg_max(regexp_replace(other_name, ' Non-migrants$', ''), year) AS name
    FROM {{flows}} WHERE other IN ('{STAYED}', '{PAIR}') GROUP BY 1
)
SELECT county_code,
       CASE WHEN county_code BETWEEN '09110' AND '09190'
            THEN regexp_replace(name, ' Pl[a-z]*( R[a-z]*)?$', '') || ' Planning Region' ELSE name END AS county,
       state_code, state, first_year, last_year, last_year = max(last_year) OVER () AS is_current
FROM named LEFT JOIN (SELECT state_code, arg_max(state, year) AS state FROM {{groups}} GROUP BY 1) USING (state_code)
ORDER BY county_code"""  # noqa: S608
