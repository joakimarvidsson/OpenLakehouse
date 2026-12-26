"""The sectors of the North American Industry Classification System (NAICS), by the first two digits of a code."""

SECTORS = {
    "11": "Farming, forestry, fishing",
    "21": "Mining, oil and gas",
    "22": "Electricity, gas and water",
    "23": "Construction",
    "31": "Manufacturing",
    "32": "Manufacturing",
    "33": "Manufacturing",
    "42": "Wholesale",
    "44": "Shops",
    "45": "Shops",
    "48": "Transport and storage",
    "49": "Transport and storage",
    "51": "Information and software",
    "52": "Finance and insurance",
    "53": "Real estate and rental",
    "54": "Professional, scientific and technical services",
    "55": "Management of companies",
    "56": "Support services and waste",
    "61": "Education",
    "62": "Health and social care",
    "71": "Arts, entertainment, recreation",
    "72": "Hotels and restaurants",
    "81": "Other services",
    "92": "Public administration",
}
# Areas that are not among the 50 states and the capital.
TERRITORIES = ("AS", "GU", "MP", "PR", "VI")
