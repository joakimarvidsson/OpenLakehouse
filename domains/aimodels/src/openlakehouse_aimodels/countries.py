"""Codes of the countries as Epoch AI writes them."""

_CODES = (
    "Argentina:ARG Australia:AUS Austria:AUT Bangladesh:BGD Belarus:BLR Belgium:BEL Brazil:BRA Bulgaria:BGR "
    "Canada:CAN Chile:CHL China:CHN Colombia:COL Croatia:HRV Cyprus:CYP Czechia:CZE Denmark:DNK Egypt:EGY Estonia:EST "
    "Ethiopia:ETH Finland:FIN France:FRA Germany:DEU Ghana:GHA Greece:GRC Hungary:HUN Iceland:ISL India:IND "
    "Indonesia:IDN Iraq:IRQ Ireland:IRL Israel:ISR Italy:ITA Japan:JPN Jordan:JOR Kazakhstan:KAZ Kenya:KEN Kuwait:KWT "
    "Latvia:LVA Lebanon:LBN Lithuania:LTU Luxembourg:LUX Malaysia:MYS Malta:MLT Mexico:MEX Morocco:MAR Netherlands:NLD "
    "Nigeria:NGA Norway:NOR Oman:OMN Pakistan:PAK Paraguay:PRY Peru:PER Philippines:PHL Poland:POL Portugal:PRT "
    "Qatar:QAT Romania:ROU Russia:RUS Rwanda:RWA Serbia:SRB Singapore:SGP Slovakia:SVK Slovenia:SVN Spain:ESP "
    "Sweden:SWE Switzerland:CHE Taiwan:TWN Thailand:THA Tunisia:TUN Turkey:TUR Uganda:UGA Ukraine:UKR Uruguay:URY "
    "Uzbekistan:UZB Vietnam:VNM Macao:MAC"
)
CODES = {name: code for name, code in (pair.split(":") for pair in _CODES.split())} | {
    "Hong Kong": "HKG",
    "Iran (Islamic Republic of)": "IRN",
    "Iran": "IRN",
    "New Zealand": "NZL",
    "Philippines (the)": "PHL",
    "Saudi Arabia": "SAU",
    "South Africa": "ZAF",
    "South Korea": "KOR",
    "Sri Lanka": "LKA",
    "Türkiye": "TUR",
    "United Arab Emirates": "ARE",
    "United Kingdom": "GBR",
    "United States": "USA",
    "United States of America": "USA",
}
# Names of the source that the tables write in another way
NAMES = {
    "Iran (Islamic Republic of)": "Iran",
    "Philippines (the)": "Philippines",
    "United States of America": "United States",
}
NO_COUNTRY = {"Multinational"}
