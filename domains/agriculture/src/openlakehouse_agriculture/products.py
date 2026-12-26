"""How the goods of the US Department of Agriculture relate to other tables: the price series of the World Bank
(``gld_commodities.dim_commodity``, ADR-0121) that fits best. The group follows from the name or the code."""

from __future__ import annotations

PRICES = {
    "0111000": "beef",
    "0115000": "chicken",
    "0410000": "wheat_us_hrw",
    "0422110": "rice_thai_5",
    "0430000": "barley",
    "0440000": "maize",
    "0459200": "sorghum",
    "0571120": "orange",
    "0612000": "sugar_world",
    "0711100": "coffee_arabica",
    "0813100": "soybean_meal",
    "0814200": "fish_meal",
    "2221000": "groundnuts",
    "2222000": "soybeans",
    "2631000": "cotton",
    "4232000": "soybean_oil",
    "4234000": "groundnut_oil",
    "4236000": "sunflower_oil",
    "4239100": "rapeseed_oil",
    "4242000": "coconut_oil",
    "4243000": "palm_oil",
    "4244000": "palm_kernel_oil",
}
_GROUPS = (
    ("00", "Animals"),
    ("01", "Meat"),
    ("02", "Dairy"),
    ("04", "Grains"),
    ("05", "Fruit and nuts"),
    ("06", "Sugar"),
    ("07", "Coffee"),
    ("08", "Oilseed meal and fish meal"),
    ("22", "Oilseeds"),
    ("26", "Cotton"),
    ("42", "Vegetable oils"),
)


def group(code: str) -> str:
    return next((name for start, name in _GROUPS if code.startswith(start)), "Other")
