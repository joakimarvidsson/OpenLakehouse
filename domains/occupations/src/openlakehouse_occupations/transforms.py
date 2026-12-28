"""SQL of the occupations pipeline (DuckDB)."""

from __future__ import annotations

# The index of AI use has the six digits of the SOC, and O*NET divides some of these occupations further
OCCUPATION_SQL = """
SELECT o.occupation_code, o.title AS occupation, o.description, g.occupation_group,
       try_cast(z.job_zone AS INTEGER) AS job_zone,
       round(100 * try_cast(a.exposure AS DOUBLE), 2) AS ai_exposure_pct,
       round(try_cast(r.exposure AS DOUBLE), 3) AS robot_exposure
FROM occupation_raw o
LEFT JOIN groups g ON g.group_code = left(o.occupation_code, 2)
LEFT JOIN job_zone_raw z USING (occupation_code)
LEFT JOIN ai_occupation_raw a ON a.soc_code = left(o.occupation_code, 7)
LEFT JOIN robot_occupation_raw r ON r.occupation_code = o.occupation_code
"""

SKILL_SQL = """
SELECT r.occupation_code, r.element_id AS skill_id, any_value(r.element) AS skill, any_value(k.kind) AS kind,
       max(try_cast(r.value AS DOUBLE)) FILTER (r.scale = 'IM') AS importance,
       max(try_cast(r.value AS DOUBLE)) FILTER (r.scale = 'LV' AND r.not_relevant IS DISTINCT FROM 'Y') AS level,
       coalesce(bool_or(r.suppress = 'Y'), false) AS is_uncertain
FROM rating_raw r JOIN kinds k USING (file) GROUP BY r.occupation_code, r.element_id
"""

# The index names tasks by their text
TASK_SQL = """
WITH rated AS (
    SELECT occupation_code, task_id, max(try_cast(value AS DOUBLE)) FILTER (scale = 'IM') AS importance,
           max(try_cast(value AS DOUBLE)) FILTER (scale = 'RT') AS relevance_pct
    FROM task_rating_raw GROUP BY ALL
), used AS (SELECT lower(task) AS words, max(try_cast(coverage AS DOUBLE)) AS coverage FROM ai_task_raw GROUP BY ALL)
SELECT t.occupation_code, try_cast(t.task_id AS INTEGER) AS task_id, t.task, t.task_type = 'Core' AS is_core,
       r.importance, r.relevance_pct, round(100 * u.coverage, 1) AS ai_coverage_pct
FROM task_raw t LEFT JOIN rated r USING (occupation_code, task_id) LEFT JOIN used u ON u.words = lower(t.task)
"""

EDUCATION_SQL = """
SELECT occupation_code, try_cast(category AS INTEGER) AS education_level, try_cast(value AS DOUBLE) AS share_pct
FROM education_raw WHERE scale IN ('RL', 'RQ')  -- the question has new words since 2026
"""

SOFTWARE_SQL = """
SELECT occupation_code, software, min(category) AS category, bool_or(hot = 'Y') AS is_hot,
       bool_or(in_demand = 'Y') AS is_in_demand
FROM software_raw GROUP BY occupation_code, software
"""

RELATED_SQL = """
SELECT occupation_code, related_code, try_cast(position AS INTEGER) AS position,
       CASE tier WHEN 'Primary-Short' THEN 'Closest' WHEN 'Primary-Long' THEN 'Close' ELSE 'Further' END AS closeness
FROM related_raw
"""

TITLE_SQL = "SELECT DISTINCT occupation_code, job_title FROM job_title_raw WHERE job_title IS NOT NULL"

# ----------------------------------------------------------------------------------------------- Gold
FACT_SQL = """
WITH e AS (
    SELECT occupation_code, arg_max(education_level, (share_pct, -education_level)) AS typical,
           round(sum(share_pct) FILTER (education_level >= 6), 1) AS bachelor_or_more_pct
    FROM education GROUP BY occupation_code
), s AS (
    SELECT occupation_code, string_agg(skill, ', ' ORDER BY importance DESC, skill) FILTER (n <= 5 AND kind = 'Skill')
               AS top_skills,
           string_agg(skill, ', ' ORDER BY importance DESC, skill) FILTER (n <= 5 AND kind = 'Knowledge')
               AS top_knowledge
    FROM (SELECT *, row_number() OVER (PARTITION BY occupation_code, kind ORDER BY importance DESC, skill) AS n
          FROM skill WHERE importance IS NOT NULL) GROUP BY occupation_code
), t AS (
    SELECT occupation_code, count(*)::INTEGER AS tasks, count(*) FILTER (ai_coverage_pct > 0)::INTEGER AS ai_tasks
    FROM task GROUP BY occupation_code
), w AS (
    SELECT occupation_code, string_agg(software, ', ' ORDER BY is_hot DESC, software) AS in_demand_software
    FROM software WHERE is_in_demand GROUP BY occupation_code
)
SELECT o.occupation_code, o.occupation, o.occupation_group, o.ai_exposure_pct,
       CASE WHEN o.ai_exposure_pct IS NOT NULL
            THEN rank() OVER (ORDER BY o.ai_exposure_pct DESC NULLS LAST)::INTEGER END AS ai_exposure_rank,
       o.robot_exposure,
       CASE WHEN o.robot_exposure IS NOT NULL
            THEN rank() OVER (ORDER BY o.robot_exposure DESC NULLS LAST)::INTEGER END AS robot_exposure_rank,
       t.tasks, t.ai_tasks, p.preparation, l.education AS typical_education, e.bachelor_or_more_pct,
       s.top_skills, s.top_knowledge, w.in_demand_software
FROM occupation o LEFT JOIN e USING (occupation_code) LEFT JOIN levels l ON l.education_level = e.typical
LEFT JOIN preparations p USING (job_zone) LEFT JOIN s USING (occupation_code) LEFT JOIN t USING (occupation_code)
LEFT JOIN w USING (occupation_code)
ORDER BY occupation_code
"""

DIM_SQL = """
SELECT occupation_code, occupation, description, occupation_group, left(occupation_code, 7) AS soc_code
FROM occupation ORDER BY occupation_code
"""

DIM_SKILL_SQL = """
SELECT s.skill_id, s.skill, s.kind, e.description
FROM (SELECT skill_id, any_value(skill) AS skill, any_value(kind) AS kind FROM skill GROUP BY skill_id) s
LEFT JOIN (SELECT element_id, any_value(description) AS description FROM element_raw GROUP BY element_id) e
     ON e.element_id = s.skill_id
ORDER BY s.kind, s.skill_id
"""

SKILL_FACT_SQL = """
SELECT s.occupation_code, s.skill_id, o.occupation, o.occupation_group, s.kind, s.skill, s.importance, s.level,
       rank() OVER (PARTITION BY s.occupation_code, s.kind ORDER BY s.importance DESC)::INTEGER AS rank_in_occupation,
       s.is_uncertain
FROM skill s JOIN occupation o USING (occupation_code) WHERE s.importance IS NOT NULL
ORDER BY s.occupation_code, s.kind, s.importance DESC, s.skill_id
"""

TASK_FACT_SQL = """
SELECT t.occupation_code, t.task_id, o.occupation, o.occupation_group, t.task, t.is_core, t.importance,
       t.relevance_pct, t.ai_coverage_pct
FROM task t JOIN occupation o USING (occupation_code)
ORDER BY t.occupation_code, t.importance DESC NULLS LAST, t.task_id
"""

SOFTWARE_FACT_SQL = """
SELECT s.occupation_code, s.software, o.occupation, o.occupation_group, s.category, s.is_hot, s.is_in_demand
FROM software s JOIN occupation o USING (occupation_code) ORDER BY s.occupation_code, s.software
"""

RELATED_FACT_SQL = """
SELECT r.occupation_code, r.related_code, o.occupation, x.occupation AS related_occupation,
       x.occupation_group AS related_group, r.position, r.closeness, o.ai_exposure_pct,
       x.ai_exposure_pct AS related_ai_exposure_pct
FROM related r JOIN occupation o USING (occupation_code) JOIN occupation x ON x.occupation_code = r.related_code
ORDER BY r.occupation_code, r.position
"""

TITLE_FACT_SQL = """
SELECT t.job_title, t.occupation_code, o.occupation, o.occupation_group
FROM title t JOIN occupation o USING (occupation_code) ORDER BY t.job_title, t.occupation_code
"""

GROUP_FACT_SQL = """
SELECT o.occupation_group, count(*)::INTEGER AS occupations, round(avg(o.ai_exposure_pct), 1) AS ai_exposure_pct,
       max(o.ai_exposure_pct) AS highest_ai_exposure_pct,
       arg_max(o.occupation, o.ai_exposure_pct) AS most_exposed_occupation,
       round(avg(o.robot_exposure), 2) AS robot_exposure, round(avg(f.bachelor_or_more_pct), 1) AS bachelor_or_more_pct
FROM occupation o JOIN fact f USING (occupation_code) GROUP BY o.occupation_group ORDER BY o.occupation_group
"""
