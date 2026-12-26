"""The yearly figures that the pipeline loads: the World Bank's code, our name of the column, a topic, a unit, and the
smallest and largest value that can be true. The World Bank's data has some that cannot, such as research spending of
31 billion percent of the economy in groups of countries that are no unions.

Each one is under CC BY 4.0. ``tests/live.py`` checks that, because some figures of the World Bank belong to others."""

from __future__ import annotations

from typing import NamedTuple


class Indicator(NamedTuple):
    code: str
    name: str
    topic: str
    unit: str
    low: float
    high: float


BIG = 1e18
INDICATORS = [
    Indicator("NY.GDP.MKTP.CD", "gdp_usd", "Economy", "US dollars", 0, BIG),
    Indicator("NY.GDP.PCAP.CD", "gdp_per_person_usd", "Economy", "US dollars", 0, 1e7),
    Indicator("NY.GDP.PCAP.PP.CD", "gdp_per_person_ppp", "Economy", "international dollars", 0, 1e7),
    Indicator("NY.GDP.MKTP.KD.ZG", "gdp_growth_pct", "Economy", "% a year", -100, 1000),
    Indicator("FP.CPI.TOTL.ZG", "inflation_pct", "Economy", "% a year", -100, 1e6),
    Indicator("SL.UEM.TOTL.ZS", "unemployment_pct", "Economy", "% of the labor force", 0, 100),
    Indicator("GC.DOD.TOTL.GD.ZS", "government_debt_pct", "Economy", "% of GDP", 0, 1000),
    Indicator("BN.CAB.XOKA.GD.ZS", "current_account_pct", "Economy", "% of GDP", -1000, 1000),
    Indicator("NE.EXP.GNFS.ZS", "exports_pct", "Economy", "% of GDP", 0, 1000),
    Indicator("NE.IMP.GNFS.ZS", "imports_pct", "Economy", "% of GDP", 0, 1000),
    Indicator("BX.KLT.DINV.WD.GD.ZS", "foreign_investment_pct", "Economy", "% of GDP", -5000, 5000),
    Indicator("SI.POV.GINI", "gini", "People", "0 = all have the same, 100 = one has all", 0, 100),
    Indicator("SP.POP.TOTL", "population", "People", "people", 0, 1e11),
    Indicator("SP.POP.GROW", "population_growth_pct", "People", "% a year", -100, 100),
    Indicator("SP.URB.TOTL.IN.ZS", "urban_population_pct", "People", "% of the population", 0, 100),
    Indicator("SP.DYN.LE00.IN", "life_expectancy_years", "People", "years", 0, 120),
    Indicator("SP.DYN.TFRT.IN", "births_per_woman", "People", "births", 0, 20),
    Indicator("SH.XPD.CHEX.GD.ZS", "health_spending_pct", "People", "% of GDP", 0, 100),
    Indicator("SE.XPD.TOTL.GD.ZS", "education_spending_pct", "People", "% of GDP", 0, 100),
    Indicator("IT.NET.USER.ZS", "internet_users_pct", "Technology", "% of the population", 0, 100),
    Indicator("GB.XPD.RSDV.GD.ZS", "research_spending_pct", "Technology", "% of GDP", 0, 100),
    Indicator("EG.ELC.ACCS.ZS", "electricity_access_pct", "Energy and land", "% of the population", 0, 100),
    Indicator("EG.USE.PCAP.KG.OE", "energy_use_kg_oil", "Energy and land", "kg of oil per person", 0, 1e6),
    Indicator("EG.FEC.RNEW.ZS", "renewable_energy_pct", "Energy and land", "% of energy used", 0, 100),
    Indicator("EN.GHG.CO2.PC.CE.AR5", "co2_tonnes_per_person", "Energy and land", "tonnes per person", 0, 1e4),
    Indicator("AG.LND.ARBL.ZS", "arable_land_pct", "Energy and land", "% of the land", 0, 100),
    Indicator("AG.LND.FRST.ZS", "forest_pct", "Energy and land", "% of the land", 0, 100),
]
BY_CODE = {i.code: i for i in INDICATORS}
