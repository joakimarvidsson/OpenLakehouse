"""Names of the groups of occupations (SOC 2018) and of the levels of preparation of O*NET."""

from __future__ import annotations

GROUPS = {
    "11": "Management",
    "13": "Business and finance",
    "15": "Computers and mathematics",
    "17": "Architecture and engineering",
    "19": "Science",
    "21": "Community and social service",
    "23": "Law",
    "25": "Education and libraries",
    "27": "Arts, design, media and sports",
    "29": "Doctors, nurses and other health professions",
    "31": "Healthcare support",
    "33": "Police, fire and security",
    "35": "Food preparation and serving",
    "37": "Cleaning and grounds maintenance",
    "39": "Personal care and service",
    "41": "Sales",
    "43": "Office and administration",
    "45": "Farming, fishing and forestry",
    "47": "Construction and mining",
    "49": "Installation and repair",
    "51": "Production",
    "53": "Transport and moving goods",
    "55": "Military",
}
# Job zones of O*NET. Zones 1 and 2 are one since 2025.
PREPARATION = {
    1: "Little or some",
    2: "Little or some",
    3: "Medium",
    4: "Considerable",
    5: "Extensive",
}
# File of O*NET: the kind of what an occupation needs
KINDS = {
    "essential_skills": "Skill",
    "transferable_skills": "Skill",
    "knowledge": "Knowledge",
    "abilities": "Ability",
    "work_activities": "Activity",
}
# Levels of the question on education, shortened
EDUCATION = {
    1: "Less than high school",
    2: "High school",
    3: "Certificate after high school",
    4: "Some college",
    5: "Associate's degree",
    6: "Bachelor's degree",
    7: "Certificate after a bachelor's degree",
    8: "Master's degree",
    9: "Certificate after a master's degree",
    10: "Professional degree, such as in law or medicine",
    11: "Doctoral degree",
    12: "Training after a doctoral degree",
}
