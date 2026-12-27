"""SQL of the colleges pipeline, and the words for the codes of the source."""

from __future__ import annotations

NEWEST = "newest"  # the part of Bronze with the newest figure of each kind
OWNERS = {"1": "public", "2": "private, not for profit", "3": "private, for profit"}
MAIN_DEGREES = {"0": "not classified", "1": "certificate", "2": "associate", "3": "bachelor", "4": "graduate only"}
HIGHEST_DEGREES = {"0": "none", "1": "certificate", "2": "associate", "3": "bachelor", "4": "graduate"}
PLACES = {
    f"{kind}{size}": f"{word}, {of}"
    for kind, word, sizes in (
        (1, "city", ("large", "midsize", "small")),
        (2, "suburb", ("large", "midsize", "small")),
        (3, "town", ("near a city", "distant", "remote")),
        (4, "rural", ("near a city", "distant", "remote")),
    )
    for size, of in enumerate(sizes, 1)
}
LEVELS = {
    "1": "undergraduate certificate",
    "2": "associate",
    "3": "bachelor",
    "4": "post-baccalaureate certificate",
    "5": "master",
    "6": "doctorate",
    "7": "first professional degree",
    "8": "graduate certificate",
}
# The first two digits of the Classification of Instructional Programs
FIELDS = {
    "01": "Agriculture",
    "03": "Natural resources and conservation",
    "04": "Architecture and planning",
    "05": "Area, ethnic and gender studies",
    "09": "Communication and journalism",
    "10": "Communication technology",
    "11": "Computer and information sciences",
    "12": "Personal and culinary services",
    "13": "Education",
    "14": "Engineering",
    "15": "Engineering technology",
    "16": "Languages and linguistics",
    "19": "Family and consumer sciences",
    "22": "Law and legal studies",
    "23": "English language and literature",
    "24": "Liberal arts and general studies",
    "25": "Library science",
    "26": "Biology and biomedical sciences",
    "27": "Mathematics and statistics",
    "28": "Military science",
    "29": "Military technology",
    "30": "Interdisciplinary studies",
    "31": "Parks, recreation and fitness",
    "38": "Philosophy and religious studies",
    "39": "Theology",
    "40": "Physical sciences",
    "41": "Science technology",
    "42": "Psychology",
    "43": "Security, police and firefighting",
    "44": "Public administration and social work",
    "45": "Social sciences",
    "46": "Construction",
    "47": "Mechanics and repair",
    "48": "Precision production",
    "49": "Transportation",
    "50": "Visual and performing arts",
    "51": "Health",
    "52": "Business",
    "54": "History",
    "60": "Medical residency",
    "61": "Medical residency",
}
OTHER_FIELD = "Basic skills and other"
A_YEAR, A_PROGRAM = "a year", "the whole program"


def _case(of: str, pairs: dict[str, str], other: str = "") -> str:
    rest = f" ELSE '{other}'" if other else ""
    return f"CASE {of} " + " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in pairs.items()) + f"{rest} END"


def _number(column: str, kind: str = "BIGINT") -> str:
    """Empty for NA and for figures that the source hides to protect people."""
    return f"try_cast({column} AS DOUBLE)::{kind}"


def _pct(*columns: str) -> str:
    return f"round(100 * coalesce({', '.join(f'try_cast({c} AS DOUBLE)' for c in columns)}), 2)"


COLLEGE_SQL = f"""
SELECT college_id, nullif(part, '{NEWEST}')::INT AS year, trim(name) AS name, trim(city) AS city, state AS state_code,
       zip, nullif(website, 'NA') AS website, try_cast(latitude AS DOUBLE) AS latitude,
       try_cast(longitude AS DOUBLE) AS longitude,
       {_case("place", PLACES)} AS place, {_case("owner", OWNERS)} AS owner,
       {_case("main_degree", MAIN_DEGREES)} AS main_degree,
       {_case("highest_degree", HIGHEST_DEGREES)} AS highest_degree,
       main_campus = '1' AS is_main_campus, operating = '1' AS is_open,
       CASE WHEN hbcu IN ('0', '1') THEN hbcu = '1' END AS is_hbcu,
       CASE WHEN distance_only IN ('0', '1') THEN distance_only = '1' END AS is_online_only,
       {_number("students")} AS students, {_number("graduate_students")} AS graduate_students,
       {_pct("women")} AS women_pct, {_pct("admission")} AS admission_pct, {_number("sat")} AS sat_average,
       {_number("tuition_in_state")} AS tuition_in_state_usd,
       {_number("tuition_out_of_state")} AS tuition_out_of_state_usd,
       {_number("tuition_revenue")} AS tuition_revenue_per_student_usd,
       coalesce({_number("cost_of_a_year")}, {_number("cost_of_a_program")}) AS cost_usd,
       coalesce({_number("net_price_public")}, {_number("net_price_private")}) AS net_price_usd,
       coalesce({_number("low_income_public")}, {_number("low_income_private")}) AS net_price_low_income_usd,
       CASE WHEN {_number("cost_of_a_year")} IS NOT NULL THEN '{A_YEAR}'
            WHEN {_number("cost_of_a_program")} IS NOT NULL THEN '{A_PROGRAM}' END AS price_is_for,
       {_pct("pell")} AS pell_pct, {_pct("loans")} AS loan_pct,
       {_pct("completion_4", "completion_less")} AS completion_pct,
       {_pct("retention_4", "retention_less")} AS retention_pct,
       (12 * try_cast(faculty_salary AS DOUBLE))::BIGINT AS faculty_salary_usd, {_number("endowment")} AS endowment_usd,
       {_number("debt")} AS median_debt_usd, {_number("earnings")} AS earnings_10y_usd
FROM raw ORDER BY college_id"""  # noqa: S608

PROGRAM_SQL = f"""
SELECT college_id, left(program_code, 2) || '.' || right(program_code, 2) AS program_code,
       {_case("level", LEVELS)} AS degree, level::INT AS degree_rank, rtrim(trim(program), '.') AS program,
       {_case("left(program_code, 2)", FIELDS, OTHER_FIELD)} AS field,
       {_number("awards")} AS awards, {_number("debt")} AS median_debt_usd,
       {_number("monthly_payment")} AS monthly_payment_usd, {_number("earnings_1y")} AS earnings_1y_usd,
       {_number("earnings_4y")} AS earnings_4y_usd, {_number("earners_4y")} AS earners_4y,
       {_number("usa_earnings_1y")} AS usa_earnings_1y_usd, {_number("usa_earnings_4y")} AS usa_earnings_4y_usd,
       {_number("usa_earnings_4y_low")} AS usa_earnings_4y_low_usd,
       {_number("usa_earnings_4y_high")} AS usa_earnings_4y_high_usd, {_number("usa_earners_4y")} AS usa_earners_4y
FROM raw WHERE college_id <> 'NA'  -- Without colleges abroad, which have no number.
ORDER BY college_id, program_code, degree_rank"""  # noqa: S608

# ---------------------------------------------------------------------------------------------- Gold
# The newest file wins, then the newest year in which the college was there.
DIM_COLLEGE_SQL = """
WITH years AS (
    SELECT college_id, min(year) AS first_year, max(year) AS last_year FROM colleges WHERE year IS NOT NULL GROUP BY 1
)
SELECT c.college_id, c.name AS college, c.city, c.state_code, c.zip, c.website, c.latitude, c.longitude, c.place,
       c.owner, c.main_degree, c.highest_degree, c.is_main_campus, c.is_hbcu, c.is_online_only,
       coalesce(c.year IS NULL AND c.is_open, false) AS is_open, y.first_year, y.last_year
FROM colleges c JOIN years y USING (college_id)
QUALIFY row_number() OVER (PARTITION BY c.college_id ORDER BY c.year DESC NULLS FIRST) = 1
ORDER BY c.college_id"""

_SAME_YEAR = (
    "students graduate_students women_pct admission_pct sat_average tuition_in_state_usd tuition_out_of_state_usd "
    "tuition_revenue_per_student_usd cost_usd"
).split()
# The source has these in the file of the year after: the survey asks for them when the year is over.
_YEAR_AFTER = "net_price_usd net_price_low_income_usd pell_pct loan_pct completion_pct".split()
_SAME_YEAR_TOO = "retention_pct faculty_salary_usd endowment_usd median_debt_usd".split()
_FIGURES = [*_SAME_YEAR, *_YEAR_AFTER, *_SAME_YEAR_TOO]
YEAR_SQL = f"""
WITH y AS (SELECT * FROM colleges WHERE year IS NOT NULL)
SELECT college_id, year, coalesce(a.state_code, b.state_code) AS state_code, coalesce(a.owner, b.owner) AS owner,
       coalesce(a.main_degree, b.main_degree) AS main_degree,
       {", ".join(f"a.{c}" for c in _SAME_YEAR)}, {", ".join(f"b.{c}" for c in _YEAR_AFTER)},
       CASE WHEN a.cost_usd IS NOT NULL THEN a.price_is_for ELSE b.price_is_for END AS price_is_for,
       {", ".join(f"a.{c}" for c in _SAME_YEAR_TOO)}
FROM y a FULL JOIN (SELECT * REPLACE (year - 1 AS year) FROM y) b USING (college_id, year)
WHERE coalesce({", ".join(f"a.{c}::DOUBLE" for c in (*_SAME_YEAR, *_SAME_YEAR_TOO))},
               {", ".join(f"b.{c}::DOUBLE" for c in _YEAR_AFTER)}) IS NOT NULL
ORDER BY college_id, year"""  # noqa: S608

NOW_SQL = f"""
SELECT college_id, name AS college, state_code, owner, main_degree, {", ".join(_FIGURES)}, price_is_for,
       earnings_10y_usd,
       round(median_debt_usd / nullif(earnings_10y_usd, 0), 2) AS debt_to_earnings
FROM colleges WHERE year IS NULL AND is_open
  AND coalesce({", ".join(f"{c}::DOUBLE" for c in (*_FIGURES, "earnings_10y_usd"))}) IS NOT NULL
ORDER BY college_id"""  # noqa: S608

DIM_PROGRAM_SQL = """
SELECT program_code, any_value(program) AS program, any_value(field) AS field FROM programs GROUP BY 1 ORDER BY 1"""
COLLEGE_PROGRAM_SQL = """
SELECT p.college_id, p.program_code, p.degree, c.college, p.program, p.degree_rank, c.state_code, p.field,
       p.awards, p.earnings_1y_usd,
       p.earnings_4y_usd, p.earners_4y, p.median_debt_usd, p.monthly_payment_usd
FROM programs p JOIN dim_college c USING (college_id)
WHERE coalesce(p.awards, p.earnings_1y_usd, p.earnings_4y_usd, p.median_debt_usd) IS NOT NULL
ORDER BY p.college_id, p.program_code, p.degree_rank"""
USA_PROGRAM_SQL = """
SELECT program_code, degree, any_value(program) AS program, any_value(degree_rank) AS degree_rank,
       any_value(field) AS field,
       count(*) AS colleges, sum(awards)::BIGINT AS awards, max(usa_earnings_1y_usd) AS earnings_1y_usd,
       max(usa_earnings_4y_usd) AS earnings_4y_usd, max(usa_earnings_4y_low_usd) AS earnings_4y_low_usd,
       max(usa_earnings_4y_high_usd) AS earnings_4y_high_usd, max(usa_earners_4y) AS earners_4y
FROM programs GROUP BY 1, 2 ORDER BY 1, 3"""


def _mean(column: str, places: int = 0, only: str = "true") -> str:
    """Mean over students: a college with twice the students counts twice."""
    known = f"FILTER ({column} IS NOT NULL AND {only})"
    mean = f"sum({column}::DOUBLE * students) {known} / nullif(sum(students) {known}, 0)"
    return f"round({mean}, {places})" + ("" if places else "::BIGINT")


def groups(*keys: str) -> str:
    """Colleges together, in the years in which their students are known."""
    return f"""
SELECT {", ".join(keys)}, year, count(*) AS colleges, sum(students)::BIGINT AS students,
       sum(graduate_students)::BIGINT AS graduate_students,
       {_mean("tuition_in_state_usd")} AS tuition_in_state_usd,
       {_mean("tuition_out_of_state_usd")} AS tuition_out_of_state_usd,
       {_mean("cost_usd", only=f"price_is_for = '{A_YEAR}'")} AS cost_usd,
       {_mean("net_price_usd", only=f"price_is_for = '{A_YEAR}'")} AS net_price_usd,
       {_mean("pell_pct", 1)} AS pell_pct, {_mean("loan_pct", 1)} AS loan_pct,
       {_mean("completion_pct", 1)} AS completion_pct
FROM college_year WHERE students > 0 AND owner IS NOT NULL GROUP BY ALL ORDER BY ALL"""  # noqa: S608
