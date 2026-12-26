"""The countries that the pipeline loads. Eurostat's data may be used for anything only for members of the European
Union and of EFTA, and for candidates, so other countries in its tables, such as the United States, are left out."""

from __future__ import annotations

from typing import NamedTuple


class Place(NamedTuple):
    eurostat_code: str
    country_code: str  # ISO code of three letters, or the World Bank's code of a group: the same key as in ADR-0125
    iso2: str | None
    country_name: str
    status: str
    euro_since: int | None = None


MEMBER, EFTA, CANDIDATE, GROUP = "EU member", "EFTA member", "EU candidate", "Group"
PLACES = [
    Place("EU27_2020", "EUU", None, "European Union", GROUP),
    # Eurostat's code of the euro area has the number of its members, such as EA21, and changes with it.
    Place("EA", "EMU", None, "Euro area", GROUP),
    Place("AT", "AUT", "AT", "Austria", MEMBER, 1999),
    Place("BE", "BEL", "BE", "Belgium", MEMBER, 1999),
    Place("BG", "BGR", "BG", "Bulgaria", MEMBER, 2026),
    Place("CY", "CYP", "CY", "Cyprus", MEMBER, 2008),
    Place("CZ", "CZE", "CZ", "Czechia", MEMBER),
    Place("DE", "DEU", "DE", "Germany", MEMBER, 1999),
    Place("DK", "DNK", "DK", "Denmark", MEMBER),
    Place("EE", "EST", "EE", "Estonia", MEMBER, 2011),
    Place("EL", "GRC", "GR", "Greece", MEMBER, 2001),
    Place("ES", "ESP", "ES", "Spain", MEMBER, 1999),
    Place("FI", "FIN", "FI", "Finland", MEMBER, 1999),
    Place("FR", "FRA", "FR", "France", MEMBER, 1999),
    Place("HR", "HRV", "HR", "Croatia", MEMBER, 2023),
    Place("HU", "HUN", "HU", "Hungary", MEMBER),
    Place("IE", "IRL", "IE", "Ireland", MEMBER, 1999),
    Place("IT", "ITA", "IT", "Italy", MEMBER, 1999),
    Place("LT", "LTU", "LT", "Lithuania", MEMBER, 2015),
    Place("LU", "LUX", "LU", "Luxembourg", MEMBER, 1999),
    Place("LV", "LVA", "LV", "Latvia", MEMBER, 2014),
    Place("MT", "MLT", "MT", "Malta", MEMBER, 2008),
    Place("NL", "NLD", "NL", "Netherlands", MEMBER, 1999),
    Place("PL", "POL", "PL", "Poland", MEMBER),
    Place("PT", "PRT", "PT", "Portugal", MEMBER, 1999),
    Place("RO", "ROU", "RO", "Romania", MEMBER),
    Place("SE", "SWE", "SE", "Sweden", MEMBER),
    Place("SI", "SVN", "SI", "Slovenia", MEMBER, 2007),
    Place("SK", "SVK", "SK", "Slovakia", MEMBER, 2009),
    Place("CH", "CHE", "CH", "Switzerland", EFTA),
    Place("IS", "ISL", "IS", "Iceland", EFTA),
    Place("LI", "LIE", "LI", "Liechtenstein", EFTA),
    Place("NO", "NOR", "NO", "Norway", EFTA),
    Place("AL", "ALB", "AL", "Albania", CANDIDATE),
    Place("BA", "BIH", "BA", "Bosnia and Herzegovina", CANDIDATE),
    Place("GE", "GEO", "GE", "Georgia", CANDIDATE),
    Place("MD", "MDA", "MD", "Moldova", CANDIDATE),
    Place("ME", "MNE", "ME", "Montenegro", CANDIDATE),
    Place("MK", "MKD", "MK", "North Macedonia", CANDIDATE),
    Place("RS", "SRB", "RS", "Serbia", CANDIDATE),
    Place("TR", "TUR", "TR", "Türkiye", CANDIDATE),
    Place("UA", "UKR", "UA", "Ukraine", CANDIDATE),
]
