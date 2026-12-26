"""What each price series of the World Bank is: a short key, a group, how its description begins, and the CFTC's code of
the futures market for the same goods, where there is one (``gld_positions.dim_market``, ADR-0120)."""

from __future__ import annotations

import re
from typing import NamedTuple


class Series(NamedTuple):
    key: str
    group: str
    described: str | None = None
    futures: str | None = None


_ENERGY, _DRINKS, _OILS, _GRAINS = "Energy", "Beverages", "Oils and meals", "Grains"
_FOOD, _TIMBER, _RAW = "Other food", "Timber", "Other raw materials"
_FERTILIZERS, _METALS, _PRECIOUS = "Fertilizers", "Metals and minerals", "Precious metals"

SERIES = {
    "Crude oil, average": Series("crude_oil_average", _ENERGY, "Crude oil, average"),
    "Crude oil, Brent": Series("crude_oil_brent", _ENERGY, "Crude oil, UK Brent", "06765T"),
    "Crude oil, Dubai": Series("crude_oil_dubai", _ENERGY, "Crude oil, Dubai"),
    "Crude oil, WTI": Series("crude_oil_wti", _ENERGY, "Crude oil, US, West Texas", "067651"),
    "Coal, Australian": Series("coal_australia", _ENERGY, "Coal (Australia)"),
    "Coal, South African": Series("coal_south_africa", _ENERGY, "Coal (South Africa)"),
    "Natural gas, US": Series("natural_gas_us", _ENERGY, "Natural Gas (U.S.)", "023651"),
    "Natural gas, Europe": Series("natural_gas_europe", _ENERGY, "Natural Gas (Europe)"),
    "Liquefied natural gas, Japan": Series("lng_japan", _ENERGY, "Liquefied natural gas (Japan)"),
    "Natural gas index": Series("natural_gas_index", _ENERGY, "Natural gas index"),
    "Cocoa": Series("cocoa", _DRINKS, "Cocoa", "073732"),
    "Coffee, Arabica": Series("coffee_arabica", _DRINKS, "Coffee, Arabica", "083731"),
    "Coffee, Robusta": Series("coffee_robusta", _DRINKS, "Coffee, Robusta"),
    "Tea, avg 3 auctions": Series("tea_average", _DRINKS, "Tea, average"),
    "Tea, Colombo": Series("tea_colombo", _DRINKS, "Tea (Colombo"),
    "Tea, Kolkata": Series("tea_kolkata", _DRINKS, "Tea (Kolkata"),
    "Tea, Mombasa": Series("tea_mombasa", _DRINKS, "Tea (Mombasa"),
    "Coconut oil": Series("coconut_oil", _OILS, "Coconut oil"),
    "Groundnuts": Series("groundnuts", _OILS, "Peanut (Groundnut), U.S."),
    "Fish meal": Series("fish_meal", _OILS, "Fish meal"),
    "Groundnut oil": Series("groundnut_oil", _OILS, "Peanut (Groundnut) oil"),
    "Palm oil": Series("palm_oil", _OILS, "Palm oil"),
    "Palm kernel oil": Series("palm_kernel_oil", _OILS, "Palmkernel oil"),
    "Soybeans": Series("soybeans", _OILS, "Soybeans", "005602"),
    "Soybean oil": Series("soybean_oil", _OILS, "Soybean oil", "007601"),
    "Soybean meal": Series("soybean_meal", _OILS, "Soybean meal", "026603"),
    "Rapeseed oil": Series("rapeseed_oil", _OILS, "Rapeseed Oil"),
    "Sunflower oil": Series("sunflower_oil", _OILS, "Sunflower oil"),
    "Barley": Series("barley", _GRAINS, "Barley"),
    "Maize": Series("maize", _GRAINS, "Maize", "002602"),
    "Sorghum": Series("sorghum", _GRAINS, "Sorghum"),
    "Rice, Thai 5%": Series("rice_thai_5", _GRAINS, "Rice (Thailand), 5%"),
    "Rice, Thai 25%": Series("rice_thai_25", _GRAINS, "Rice (Thailand), 25%"),
    "Rice, Thai A.1": Series("rice_thai_a1", _GRAINS, "Rice (Thailand), 100%"),
    "Rice, Viet Namese 5%": Series("rice_vietnam_5", _GRAINS, "Rice (Vietnam)"),
    "Wheat, US SRW": Series("wheat_us_srw", _GRAINS, "Wheat (U.S.), no. 2, soft", "001602"),
    "Wheat, US HRW": Series("wheat_us_hrw", _GRAINS, "Wheat (U.S.), no. 2 hard", "001612"),
    "Banana, Europe": Series(
        "banana_europe", _FOOD, "Bananas (Central & South America), major brands, free on truck (f.o.t.) Southern"
    ),
    "Banana, US": Series("banana_us", _FOOD, "Bananas (Central & South America), major brands, US"),
    "Orange": Series("orange", _FOOD, "Oranges"),
    "Beef": Series("beef", _FOOD, "Beef"),
    "Chicken": Series("chicken", _FOOD, "Chicken"),
    "Lamb": Series("lamb", _FOOD, "Lamb"),
    "Shrimps, Mexican": Series("shrimps", _FOOD, "Shrimp"),
    "Sugar, EU": Series("sugar_eu", _FOOD, "Sugar (EU)"),
    "Sugar, US": Series("sugar_us", _FOOD, "Sugar (U.S.)"),
    "Sugar, world": Series("sugar_world", _FOOD, "Sugar (World)", "080732"),
    "Tobacco, US import u.v.": Series("tobacco", _RAW, "Tobacco"),
    "Logs, Cameroon": Series("logs_cameroon", _TIMBER, "Logs (Africa)"),
    "Logs, Malaysian": Series("logs_malaysia", _TIMBER, "Logs (Southeast Asia)"),
    "Sawnwood, Cameroon": Series("sawnwood_cameroon", _TIMBER, "Sawnwood (Africa)"),
    "Sawnwood, Malaysian": Series("sawnwood_malaysia", _TIMBER, "Sawnwood (Southeast Asia)"),
    "Plywood": Series("plywood", _TIMBER, "Plywood"),
    "Cotton, A Index": Series("cotton", _RAW, "Cotton (Cotton Outlook", "033661"),
    "Rubber, TSR20": Series("rubber_tsr20", _RAW, "Rubber (Asia), TSR"),
    "Rubber, RSS3": Series("rubber_rss3", _RAW, "Rubber (Asia), RSS3"),
    "Phosphate rock": Series("phosphate_rock", _FERTILIZERS, "Phosphate rock"),
    "DAP": Series("dap", _FERTILIZERS, "DAP"),
    "TSP": Series("tsp", _FERTILIZERS, "TSP"),
    "Urea": Series("urea", _FERTILIZERS, "Urea"),
    "Potassium chloride": Series("potassium_chloride", _FERTILIZERS, "Potassium chloride (muriate"),
    "Aluminum": Series("aluminum", _METALS, "Aluminum"),
    "Iron ore, cfr spot": Series("iron_ore", _METALS, "Iron ore (any origin)"),
    "Copper": Series("copper", _METALS, "Copper", "085692"),
    "Lead": Series("lead", _METALS, "Lead"),
    "Tin": Series("tin", _METALS, "Tin"),
    "Nickel": Series("nickel", _METALS, "Nickel"),
    "Zinc": Series("zinc", _METALS, "Zinc"),
    "Gold": Series("gold", _PRECIOUS, "Gold", "088691"),
    "Platinum": Series("platinum", _PRECIOUS, "Platinum", "076651"),
    "Silver": Series("silver", _PRECIOUS, "Silver", "084691"),
}


def known(name: str) -> Series:
    """A series that is new at the World Bank gets a key from its name, until somebody adds it above."""
    return SERIES.get(name) or Series(re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"), "Not classified")
