"""The countries and groups in the Treasury's files: its codes of five digits, and the ISO codes of other sources.

The numbers are those of the Treasury International Capital (TIC) system. The groups have the codes of the
World Bank."""

from __future__ import annotations

WORLD, EURO_AREA, EUROPEAN_UNION = "WLD", "EMU", "EUU"
# fmt: off
_REGIONS = {
    "Europe": {
        "10189": "AUT", "10251": "BEL", "10405": "CYP", "10502": "DNK", "10707": "FIN", "10804": "FRA", "11002": "DEU",
        "11207": "GRC", "11401": "IRL", "11509": "ITA", "11703": "LUX", "12009": "MCO", "12106": "NLD", "12203": "NOR",
        "12319": "PRT", "12505": "ESP", "12602": "SWE", "12688": "CHE", "12807": "TUR", "13005": "GBR", "13006": "GGY",
        "13007": "JEY", "13218": "SRB", "15202": "BGR", "15288": "CZE", "15504": "HUN", "15768": "POL", "15806": "ROU",
        "16101": "RUS", "16403": "UKR", "16543": "KAZ",
    },
    "Canada": {"29998": "CAN"},
    "Latin America": {
        "30104": "ARG", "30309": "BRA", "30406": "CHL", "30503": "COL", "30589": "CRI", "31003": "ECU", "31208": "GTM",
        "31704": "MEX", "31887": "PAN", "32204": "PER", "32603": "URY", "32719": "VEN",
    },
    "Caribbean": {
        "30155": "BRB", "30228": "AIA", "30708": "CUB", "31607": "JAM", "32409": "TTO", "35254": "ABW", "35319": "BHS",
        "35602": "BMU", "35807": "VGB", "36137": "CYM", "36188": "CUW", "37303": "KNA",
    },
    "Asia": {
        "41408": "CHN", "42005": "HKG", "42102": "IND", "42218": "IDN", "42501": "ISR", "42609": "JPN", "43001": "KOR",
        "43109": "KWT", "43419": "LBN", "43605": "MYS", "44709": "PAK", "44806": "PHL", "45608": "SAU", "46019": "SGP",
        "46205": "SYR", "46302": "TWN", "46418": "THA", "46604": "ARE",
    },
    "Africa": {"53201": "LBR", "53805": "MUS", "54003": "MAR", "55719": "ZAF", "57002": "EGY"},
    "Other": {"60089": "AUS", "61689": "NZL"},
}
# fmt: on
COUNTRIES = {tic: (iso3, region) for region, codes in _REGIONS.items() for tic, iso3 in codes.items()}
GROUPS = {
    "99996": (WORLD, "World"),
    "16713": (EURO_AREA, "Euro area"),
    "16721": (EUROPEAN_UNION, "European Union"),
}
SECTORS = {"99990": "official", "99991": "private"}
# The sums of the regions, whose parts are above, and organisations. They are only for our checks.
ALL_COUNTRIES, ORGANISATIONS = "69995", "79995"
REGION_TOTALS = ("19992", "29998", "39942", "34401", "49999", "59994", "69906")
TOTALS = {ALL_COUNTRIES, ORGANISATIONS, "72907", "76929", *REGION_TOTALS} - set(COUNTRIES)
