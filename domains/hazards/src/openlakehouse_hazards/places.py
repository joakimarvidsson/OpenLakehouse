"""Where storms and earthquakes happen: states, sea areas and countries."""

from __future__ import annotations

import re

from openlakehouse.pipelines.us_states import STATES

# NOAA's number of a state is the one of the Census Bureau, but it has its own for territories and sea areas.
_NUMBERS = (
    "1AL 2AK 4AZ 5AR 6CA 8CO 9CT 10DE 11DC 12FL 13GA 15HI 16ID 17IL 18IN 19IA 20KS 21KY "
    "22LA 23ME 24MD 25MA 26MI 27MN 28MS 29MO 30MT 31NE 32NV 33NH 34NJ 35NM 36NY 37NC 38ND 39OH "
    "40OK 41OR 42PA 44RI 45SC 46SD 47TN 48TX 49UT 50VT 51VA 53WA 54WV 55WI 56WY 96VI 97AS 98GU "
    "99PR"
)
STATE_OF: dict[str, str] = {n[:-2]: n[-2:] for n in _NUMBERS.split()}
TERRITORIES = {
    "PR": ("Puerto Rico", "PRI"),
    "VI": ("US Virgin Islands", "VIR"),
    "GU": ("Guam", "GUM"),
    "AS": ("American Samoa", "ASM"),
}
SEAS = {
    "81": "Lake St. Clair",
    "82": "Waters around the Northern Mariana Islands",
    "83": "Waters around Guam",
    "84": "Waters around Hawaii",
    "85": "Gulf of Mexico",
    "86": "Eastern Pacific Ocean",
    "87": "Southern Atlantic coast",
    "88": "Northern Atlantic coast",
    "89": "Gulf of Alaska",
    "90": "Lake Huron",
    "91": "Lake Michigan",
    "92": "Lake Superior",
    "93": "St. Lawrence River",
    "94": "Lake Ontario",
    "95": "Lake Erie",
}
OCEAN = "OCEAN"
# Names of countries in the catalogue of earthquakes -> ISO code of three letters
COUNTRIES = {
    "Afghanistan": "AFG",
    "Albania": "ALB",
    "Algeria": "DZA",
    "Angola": "AGO",
    "Anguilla": "AIA",
    "Antarctica": "ATA",
    "Antigua and Barbuda": "ATG",
    "Argentina": "ARG",
    "Armenia": "ARM",
    "Australia": "AUS",
    "Austria": "AUT",
    "Azerbaijan": "AZE",
    "Bahamas": "BHS",
    "Bangladesh": "BGD",
    "Barbados": "BRB",
    "Belgium": "BEL",
    "Belize": "BLZ",
    "Bermuda": "BMU",
    "Bhutan": "BTN",
    "Bolivia": "BOL",
    "Bosnia and Herzegovina": "BIH",
    "Botswana": "BWA",
    "Brazil": "BRA",
    "Bulgaria": "BGR",
    "Burma": "MMR",
    "Burma (Myanmar)": "MMR",
    "Burundi": "BDI",
    "Cabo Verde": "CPV",
    "Cameroon": "CMR",
    "Canada": "CAN",
    "Cayman Islands": "CYM",
    "Central African Republic": "CAF",
    "Chad": "TCD",
    "Chile": "CHL",
    "China": "CHN",
    "Colombia": "COL",
    "Comoros": "COM",
    "Costa Rica": "CRI",
    "Croatia": "HRV",
    "Cuba": "CUB",
    "Cyprus": "CYP",
    "Czechia": "CZE",
    "Democratic Republic of the Congo": "COD",
    "Djibouti": "DJI",
    "Dominica": "DMA",
    "Dominican Republic": "DOM",
    "Ecuador": "ECU",
    "Egypt": "EGY",
    "El Salvador": "SLV",
    "Equatorial Guinea": "GNQ",
    "Eritrea": "ERI",
    "Eswatini": "SWZ",
    "Ethiopia": "ETH",
    "Federated States of Micronesia": "FSM",
    "Fiji": "FJI",
    "Finland": "FIN",
    "France": "FRA",
    "French Guiana": "GUF",
    "French Polynesia": "PYF",
    "French Southern Territories": "ATF",
    "Gabon": "GAB",
    "Georgia": "GEO",
    "Germany": "DEU",
    "Ghana": "GHA",
    "Greece": "GRC",
    "Greenland": "GRL",
    "Grenada": "GRD",
    "Guadeloupe": "GLP",
    "Guatemala": "GTM",
    "Guinea": "GIN",
    "Guyana": "GUY",
    "Haiti": "HTI",
    "Honduras": "HND",
    "Hungary": "HUN",
    "Iceland": "ISL",
    "India": "IND",
    "Indonesia": "IDN",
    "Iran": "IRN",
    "Iraq": "IRQ",
    "Israel": "ISR",
    "Italy": "ITA",
    "Jamaica": "JAM",
    "Japan": "JPN",
    "Jordan": "JOR",
    "Kazakhstan": "KAZ",
    "Kenya": "KEN",
    "Kiribati": "KIR",
    "Kosovo": "XKX",
    "Kuwait": "KWT",
    "Kyrgyzstan": "KGZ",
    "Laos": "LAO",
    "Lebanon": "LBN",
    "Lesotho": "LSO",
    "Libya": "LBY",
    "Madagascar": "MDG",
    "Malawi": "MWI",
    "Malaysia": "MYS",
    "Maldives": "MDV",
    "Malta": "MLT",
    "Marshall Islands": "MHL",
    "Martinique": "MTQ",
    "Mauritania": "MRT",
    "Mauritius": "MUS",
    "Mayotte": "MYT",
    "MX": "MEX",
    "Mexico": "MEX",
    "Micronesia": "FSM",
    "Moldova": "MDA",
    "Mongolia": "MNG",
    "Montenegro": "MNE",
    "Montserrat": "MSR",
    "Morocco": "MAR",
    "Mozambique": "MOZ",
    "Myanmar": "MMR",
    "Namibia": "NAM",
    "Nepal": "NPL",
    "Netherlands": "NLD",
    "New Caledonia": "NCL",
    "New Zealand": "NZL",
    "Nicaragua": "NIC",
    "Niger": "NER",
    "Nigeria": "NGA",
    "Niue": "NIU",
    "North Korea": "PRK",
    "North Macedonia": "MKD",
    "Northern Mariana Islands": "MNP",
    "Norway": "NOR",
    "Oman": "OMN",
    "Pakistan": "PAK",
    "Palau": "PLW",
    "Palestinian Territory": "PSE",
    "Panama": "PAN",
    "Papua New Guinea": "PNG",
    "Paraguay": "PRY",
    "Peru": "PER",
    "Philippines": "PHL",
    "Poland": "POL",
    "Portugal": "PRT",
    "Republic of the Congo": "COG",
    "Reunion": "REU",
    "Romania": "ROU",
    "Russia": "RUS",
    "Rwanda": "RWA",
    "Saint Eustatius and Saba": "BES",
    "Saint Helena": "SHN",
    "Saint Kitts and Nevis": "KNA",
    "Saint Lucia": "LCA",
    "Saint Pierre and Miquelon": "SPM",
    "Saint Vincent and the Grenadines": "VCT",
    "Samoa": "WSM",
    "Sao Tome and Principe": "STP",
    "Saudi Arabia": "SAU",
    "Senegal": "SEN",
    "Serbia": "SRB",
    "Slovakia": "SVK",
    "Slovenia": "SVN",
    "Solomon Islands": "SLB",
    "Somalia": "SOM",
    "South Africa": "ZAF",
    "South Korea": "KOR",
    "South Sudan": "SSD",
    "Spain": "ESP",
    "Sri Lanka": "LKA",
    "Sudan": "SDN",
    "Suriname": "SUR",
    "Svalbard and Jan Mayen": "SJM",
    "Sweden": "SWE",
    "Switzerland": "CHE",
    "Syria": "SYR",
    "Taiwan": "TWN",
    "Tajikistan": "TJK",
    "Tanzania": "TZA",
    "Thailand": "THA",
    "Timor Leste": "TLS",
    "Tokelau": "TKL",
    "Tonga": "TON",
    "Trinidad and Tobago": "TTO",
    "Tunisia": "TUN",
    "Turkey": "TUR",
    "Turkmenistan": "TKM",
    "Tuvalu": "TUV",
    "Uganda": "UGA",
    "Ukraine": "UKR",
    "United Arab Emirates": "ARE",
    "United Kingdom": "GBR",
    "Uzbekistan": "UZB",
    "Vanuatu": "VUT",
    "Venezuela": "VEN",
    "Vietnam": "VNM",
    "Wallis and Futuna": "WLF",
    "Yemen": "YEM",
    "Zambia": "ZMB",
    "Zimbabwe": "ZWE",
}
# Parts of countries that strong earthquakes are named after, without the country.
_PARTS = {
    "Sumatra": "IDN",
    "Nias": "IDN",
    "Bengkulu": "IDN",
    "Java": "IDN",
    "Sulawesi": "IDN",
    "Kuril Islands": "RUS",
    "Kamchatka": "RUS",
    "Sakhalin": "RUS",
    "Sichuan": "CHN",
    "Xizang": "CHN",
    "Qinghai": "CHN",
    "Xinjiang": "CHN",
    "Hokkaido": "JPN",
    "Honshu": "JPN",
    "Kyushu": "JPN",
    "Ryukyu": "JPN",
    "Mindanao": "PHL",
    "Kahramanmaras": "TUR",
    "Tokachi": "JPN",
    "New Ireland": "PNG",
    "Alaska": "AK",
    "Aleutian": "AK",
}
_STATES = {name: code for code, (name, _, _) in STATES.items()} | {c: c for c in STATES}
del _STATES["Georgia"]  # the country has strong earthquakes, the state had none since 1976 at least
_STATES |= {name: code for code, (name, _) in TERRITORIES.items()} | {"U.S. Virgin Islands": "VI"}
_WHERE = re.compile(
    r"^(near the (\w+ )?coast of |off the (\w+ )?coast of )?((north|south|east|west|central|southeast|southwest|"
    r"northeast|northwest)(ern)? )?",
    re.I,
)


def place_of(text: str) -> str:
    """The place_code of an earthquake: a US state, else a country, else the ocean. ``190 km SSE of Baubau, Indonesia``
    has the nearest country at its end. ``south of the Fiji Islands`` and ridges in the sea have none."""
    end = text.rsplit(",", 1)[-1].strip()
    end = re.sub(r"^\d{4} (Great )?| (region|Earthquake|Aftershock)$", "", end).strip()
    names = [end] if "," in text else [end, _WHERE.sub("", end)]
    for name in names:
        if name in _STATES:
            return _STATES[name]
        if name in COUNTRIES:
            return COUNTRIES[name]
    if not re.match(r"(north|south|east|west)\w* of ", text):
        for part, code in _PARTS.items():
            if part in text:
                return code
    return OCEAN


def county_name(text: str) -> str:
    """``ST. MARY'S`` -> ``St. Mary's``, ``MCLEAN`` -> ``McLean``, ``NORFOLK (C)`` -> ``Norfolk``"""
    text = re.sub(r"\s*\(C\)$", "", text.strip())
    words = re.sub(r"[A-Za-z]+('[A-Za-z]\b)?", lambda m: m.group(0).capitalize(), text)
    return re.sub(r"\bMc([a-z])", lambda m: "Mc" + m.group(1).upper(), words)
