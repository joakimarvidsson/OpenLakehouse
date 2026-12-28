"""The sets of foods, the nutrients that are kept, and how much of each an adult needs in a day."""

from __future__ import annotations

from typing import NamedTuple

# Name in the files of the source: name here, and what it is
SETS = {
    "foundation_food": (
        "Basic foods, analyzed again",
        "Raw and simple foods that the laboratory analyzed since 2019. New ones come twice a year",
    ),
    "sr_legacy_food": (
        "Standard reference",
        "The reference table of the USA for basic and prepared foods. It ended in 2018",
    ),
    "survey_fndds_food": (
        "As people eat them",
        "Foods and dishes that people in the USA name in the national survey, with the amounts that they eat",
    ),
}


class Nutrient(NamedTuple):
    ids: tuple[int, ...]  # numbers in the source, the best first: laboratories measure some in several ways
    name: str
    unit: str  # as in the source: g, mg or µg
    group: str
    daily: float | None = None  # Daily Value for adults and children from four years (21 CFR 101.9)
    limit: bool = False  # the Daily Value is what one should stay under


MACRO, MINERAL, VITAMIN, FAT, OTHER = "Main nutrients", "Minerals", "Vitamins", "Kinds of fat", "Other"
NUTRIENTS = (
    Nutrient((1008, 2048, 2047), "Energy", "kcal", MACRO, 2000),
    Nutrient((1003,), "Protein", "g", MACRO, 50),
    Nutrient((1004, 1085), "Fat", "g", MACRO, 78, True),
    Nutrient((1005, 1050), "Carbohydrate", "g", MACRO, 275),
    Nutrient((2000, 1063), "Sugar", "g", MACRO),
    Nutrient((1079, 2033), "Fiber", "g", MACRO, 28),
    Nutrient((1051,), "Water", "g", MACRO),
    Nutrient((1258,), "Saturated fat", "g", FAT, 20, True),
    Nutrient((1292,), "Monounsaturated fat", "g", FAT),
    Nutrient((1293,), "Polyunsaturated fat", "g", FAT),
    Nutrient((1257,), "Trans fat", "g", FAT),
    Nutrient((1278, 2023), "Omega-3 EPA", "g", FAT),
    Nutrient((1272, 2025), "Omega-3 DHA", "g", FAT),
    Nutrient((1253,), "Cholesterol", "mg", FAT, 300, True),
    Nutrient((1093,), "Sodium", "mg", MINERAL, 2300, True),
    Nutrient((1087,), "Calcium", "mg", MINERAL, 1300),
    Nutrient((1089,), "Iron", "mg", MINERAL, 18),
    Nutrient((1090,), "Magnesium", "mg", MINERAL, 420),
    Nutrient((1091,), "Phosphorus", "mg", MINERAL, 1250),
    Nutrient((1092,), "Potassium", "mg", MINERAL, 4700),
    Nutrient((1095,), "Zinc", "mg", MINERAL, 11),
    Nutrient((1098,), "Copper", "mg", MINERAL, 0.9),
    Nutrient((1101,), "Manganese", "mg", MINERAL, 2.3),
    Nutrient((1103,), "Selenium", "µg", MINERAL, 55),
    Nutrient((1106,), "Vitamin A", "µg", VITAMIN, 900),
    Nutrient((1162,), "Vitamin C", "mg", VITAMIN, 90),
    Nutrient((1114,), "Vitamin D", "µg", VITAMIN, 20),
    Nutrient((1109,), "Vitamin E", "mg", VITAMIN, 15),
    Nutrient((1185,), "Vitamin K", "µg", VITAMIN, 120),
    Nutrient((1165,), "Vitamin B1 (thiamin)", "mg", VITAMIN, 1.2),
    Nutrient((1166,), "Vitamin B2 (riboflavin)", "mg", VITAMIN, 1.3),
    Nutrient((1167,), "Vitamin B3 (niacin)", "mg", VITAMIN, 16),
    Nutrient((1170,), "Vitamin B5 (pantothenic acid)", "mg", VITAMIN, 5),
    Nutrient((1175,), "Vitamin B6", "mg", VITAMIN, 1.7),
    Nutrient((1176,), "Vitamin B7 (biotin)", "µg", VITAMIN, 30),
    Nutrient((1190, 1177), "Vitamin B9 (folate)", "µg", VITAMIN, 400),
    Nutrient((1178,), "Vitamin B12", "µg", VITAMIN, 2.4),
    Nutrient((1180,), "Choline", "mg", VITAMIN, 550),
    Nutrient((1018,), "Alcohol", "g", OTHER),
    Nutrient((1057,), "Caffeine", "mg", OTHER),
    Nutrient((1058,), "Theobromine", "mg", OTHER),
    Nutrient((1122,), "Lycopene", "µg", OTHER),
    Nutrient((1123,), "Lutein and zeaxanthin", "µg", OTHER),
)
UNITS = {"KCAL": "kcal", "G": "g", "MG": "mg", "UG": "µg"}
RICH = 20  # % of the Daily Value: the Food and Drug Administration calls this much of a nutrient "high"

# Column in fct_food and its nutrient, for 100 g of the food
COLUMNS = {
    "energy_kcal": "Energy",
    "protein_g": "Protein",
    "fat_g": "Fat",
    "saturated_fat_g": "Saturated fat",
    "carbohydrate_g": "Carbohydrate",
    "sugar_g": "Sugar",
    "fiber_g": "Fiber",
    "water_g": "Water",
    "cholesterol_mg": "Cholesterol",
    "sodium_mg": "Sodium",
    "calcium_mg": "Calcium",
    "iron_mg": "Iron",
    "magnesium_mg": "Magnesium",
    "potassium_mg": "Potassium",
    "zinc_mg": "Zinc",
    "vitamin_a_ug": "Vitamin A",
    "vitamin_c_mg": "Vitamin C",
    "vitamin_d_ug": "Vitamin D",
    "vitamin_b12_ug": "Vitamin B12",
    "caffeine_mg": "Caffeine",
    "alcohol_g": "Alcohol",
}

# Food and nutrient where the source has µg for mg, or the point at the wrong place: 370 mg of copper in 100 g of a
# toddler drink would be poison. These stay in Bronze and are left out after it.
MISTAKES = (
    (172294, 1098),  # toddler drink, copper 370 mg
    (172294, 1101),  # the same, manganese 124 mg
    (173174, 1101),  # shake mix, manganese 269 mg
    (174181, 1101),  # shake mix, manganese 125 mg
    (168966, 1101),  # infant formula, manganese 77 mg
    (168972, 1101),  # infant formula, manganese 55 mg
    (172324, 1101),  # infant formula, manganese 52 mg
    (171873, 1101),  # chocolate drink, manganese 15 mg
    (173487, 1162),  # baby food of apple and carrot, vitamin C 2,732 mg
)
