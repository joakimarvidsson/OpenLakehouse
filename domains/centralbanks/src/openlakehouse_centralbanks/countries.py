"""The countries of the BIS: its codes of two letters, the ISO codes of three letters that other sources use, and
who has the euro since when."""

from __future__ import annotations

import datetime as dt

EURO_AREA = "EMU"  # the code of the World Bank
WORLD = "WLD"  # the same
# fmt: off
ISO3 = {
    "AE": "ARE", "AR": "ARG", "AT": "AUT", "AU": "AUS", "BE": "BEL", "BG": "BGR", "BR": "BRA", "CA": "CAN", "CH": "CHE",
    "CL": "CHL", "CN": "CHN", "CO": "COL", "CY": "CYP", "CZ": "CZE", "DE": "DEU", "DK": "DNK", "DZ": "DZA", "EE": "EST",
    "ES": "ESP", "FI": "FIN", "FR": "FRA", "GB": "GBR", "GR": "GRC", "HK": "HKG", "HR": "HRV", "HU": "HUN", "ID": "IDN",
    "IE": "IRL", "IL": "ISR", "IN": "IND", "IS": "ISL", "IT": "ITA", "JP": "JPN", "KR": "KOR", "KW": "KWT", "LT": "LTU",
    "LU": "LUX", "LV": "LVA", "MA": "MAR", "MK": "MKD", "MT": "MLT", "MX": "MEX", "MY": "MYS", "NL": "NLD", "NO": "NOR",
    "NZ": "NZL", "PE": "PER", "PH": "PHL", "PL": "POL", "PT": "PRT", "RO": "ROU", "RS": "SRB", "RU": "RUS", "SA": "SAU",
    "SE": "SWE", "SG": "SGP", "SI": "SVN", "SK": "SVK", "TH": "THA", "TR": "TUR", "US": "USA", "XM": EURO_AREA,
    "XW": WORLD, "ZA": "ZAF",
}
_JOINED = {
    1999: ("AUT", "BEL", "DEU", "ESP", "FIN", "FRA", "IRL", "ITA", "LUX", "NLD", "PRT"),
    2001: ("GRC",), 2007: ("SVN",), 2008: ("CYP", "MLT"), 2009: ("SVK",), 2011: ("EST",), 2014: ("LVA",),
    2015: ("LTU",), 2023: ("HRV",), 2026: ("BGR",),
}
# fmt: on
EURO_SINCE = {code: dt.date(year, 1, 1) for year, codes in _JOINED.items() for code in codes}
