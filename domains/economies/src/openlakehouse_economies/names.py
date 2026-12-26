"""Which economies and indicators are loaded, in plain words."""

from __future__ import annotations

# ISO code of three letters: region. Names come from the OECD.
REGIONS: dict[str, str] = {
    **dict.fromkeys(["CAN", "MEX", "USA"], "North America"),
    **dict.fromkeys(["ARG", "BRA", "CHL", "COL", "CRI", "PER"], "Latin America"),
    **dict.fromkeys(["CHN", "IDN", "IND", "JPN", "KOR", "THA"], "Asia"),
    **dict.fromkeys(["AUS", "NZL"], "Oceania"),
    **dict.fromkeys(["ISR", "SAU", "TUR", "ZAF"], "Middle East and Africa"),
    **dict.fromkeys(
        "AUT BEL BGR CHE CZE DEU DNK ESP EST FIN FRA GBR GRC HRV HUN IRL ISL ITA LTU LUX LVA NLD NOR POL PRT ROU RUS "
        "SVK SVN SWE".split(),
        "Europe",
    ),
}
# Groups have codes that are no ISO codes. The OECD writes the euro area differently in each table.
GROUPS: dict[str, tuple[str, str]] = {
    "EURO": ("Euro area", "Europe"),
    "EU": ("European Union", "Europe"),
    "G7": ("G7", "World"),
    "G20": ("G20", "World"),
    "OECD": ("OECD", "World"),
    "W": ("World", "World"),
}
EURO_AREA = ["EA21", "EA20", "EA17", "EA"]  # the first one that has a number wins
RENAMED = {"China (People’s Republic of)": "China", "Slovak Republic": "Slovakia", "Korea": "South Korea"}

# Column, the OECD's series, factor, unit, and name for people.
MONTH: list[tuple[str, str, float, str, str]] = [
    ("unemployment_pct", "UNEMP.PT_LF._Z", 1, "%", "Unemployment rate"),
    ("inflation_pct", "CPI._T", 1, "%", "Inflation"),
    ("core_inflation_pct", "CPI._TXCP01_NRG", 1, "%", "Inflation without food and energy"),
    ("long_rate_pct", "IRLT.PA._Z", 1, "%", "Interest rate, ten years"),
    ("short_rate_pct", "IR3TIB.PA._Z", 1, "%", "Interest rate, three months"),
    ("share_prices_change_1y_pct", "SHARE.GR.GY", 1, "%", "Share prices, change in a year"),
    ("production_change_1y_pct", "PRVM.GR.GY", 1, "%", "Manufacturing, change in a year"),
    ("retail_change_1y_pct", "TOVM.GR.GY", 1, "%", "Retail trade, change in a year"),
    ("wages_change_1y_pct", "H_EARN.GR.GY", 1, "%", "Hourly pay in manufacturing, change in a year"),
    ("exports_usd", "EX.USD._Z", 1e9, "US dollars", "Exports of goods in a month"),
    ("imports_usd", "IM.USD._Z", 1e9, "US dollars", "Imports of goods in a month"),
    ("units_per_usd", "CC.XDC_USD._Z", 1, "units", "National currency for one US dollar"),
    ("consumer_confidence", "CCICP.PB._Z", 1, "points", "Consumer confidence"),
    ("business_confidence", "BCICP.PB._Z", 1, "points", "Business confidence"),
    ("leading_indicator", "LI.IX._Z", 1, "points", "Leading indicator"),
]
QUARTER: list[tuple[str, str, float, str, str]] = [
    ("gdp_growth_pct", "B1GQ_Q.GR.G1", 1, "%", "Economic growth in a quarter"),
    ("gdp_change_1y_pct", "B1GQ_Q.GR.GY", 1, "%", "Economic growth in a year"),
    ("consumption_change_1y_pct", "P3_S1M_Q.GR.GY", 1, "%", "Spending of households, change in a year"),
    ("investment_change_1y_pct", "P51G_Q.GR.GY", 1, "%", "Investment, change in a year"),
    ("unit_labour_cost_change_1y_pct", "ULC.GR.GY", 1, "%", "Labour cost of a product, change in a year"),
    ("current_account_pct_gdp", "CA_GDP.PT_B1GQ._Z", 1, "% of GDP", "Current account"),
]
# Inflation of the outlook: the harmonised index, the national one, or prices of consumption, whichever there is.
OUTLOOK: list[tuple[str, str]] = [
    ("gdp_growth_pct", "GDPV_ANNPCT"),
    ("core_inflation_pct", "PCORE_YTYPCT"),
    ("unemployment_pct", "UNR"),
    ("budget_balance_pct_gdp", "NLGQ"),
    ("public_debt_pct_gdp", "GGFLQ"),
    ("current_account_pct_gdp", "CBGDPR"),
    ("short_rate_pct", "IRS"),
    ("long_rate_pct", "IRL"),
]
INFLATION = ["CPIH_YTYPCT", "CPI_YTYPCT", "PCP_YTYPCT"]
