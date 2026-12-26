"""The region and ISO 3166 code of each country code of the US Department of Agriculture.

Its codes are its own: AU is Austria and AS is Australia. Regions follow the United Nations' geographic regions (M49),
with the Americas and Asia split further. Countries that no longer exist, groups and Kosovo have no ISO code.
"""

from __future__ import annotations

_REGIONS = {
    "Africa": "AG:DZA AO:AGO BC:BWA BY:BDI CD:TCD CF:COG CG:COD CM:CMR CN:COM CT:CAF CV:CPV DJ:DJI DM:BEN EG:EGY "
    "EK:GNQ ER:ERI ET:ETH FT:- GA:GMB GB:GAB GH:GHA GU:GIN IV:CIV KE:KEN LI:LBR LT:LSO LY:LBY MA:MDG MI:MWI ML:MLI "
    "MO:MAR MP:MUS MR:MRT MZ:MOZ NG:NER NI:NGA OD:SSD PU:GNB RE:REU RH:ZWE RW:RWA SE:SYC SF:ZAF SG:SEN SL:SLE SO:SOM "
    "SU:SDN TO:TGO TP:STP TS:TUN TZ:TZA UG:UGA UV:BFA WA:NAM WZ:SWZ ZA:ZMB",
    "North America": "BD:BMU CA:CAN GL:GRL US:USA",
    "Latin America and the Caribbean": "AC:ATG AR:ARG BB:BRB BF:BHS BH:BLZ BL:BOL BR:BRA CI:CHL CO:COL CS:CRI CU:CUB "
    "DR:DOM EC:ECU ES:SLV GJ:GRD GP:GLP GT:GTM GY:GUY HA:HTI HO:HND JM:JAM MB:MTQ MX:MEX NA:- NS:SUR NU:NIC PA:PRY "
    "PE:PER PN:PAN RQ:PRI SC:KNA ST:LCA TD:TTO UY:URY VE:VEN VO:VIR Y2:-",
    "East Asia": "CH:CHN HK:HKG JA:JPN KN:PRK KS:KOR MC:MAC MG:MNG TW:TWN",
    "South-East Asia": "BM:MMR BX:BRN CB:KHM ID:IDN LA:LAO MY:MYS RP:PHL SN:SGP TH:THA VM:VNM",
    "South Asia": "AF:AFG BG:BGD BT:BTN CE:LKA IN:IND IR:IRN MV:MDV NP:NPL PK:PAK",
    "West and Central Asia": "AJ:AZE AM:ARM BA:BHR CY:CYP GG:GEO GZ:PSE IS:ISR IZ:IRQ JO:JOR KG:KGZ KU:KWT KZ:KAZ "
    "LE:LBN MU:OMN QA:QAT SA:SAU SY:SYR TC:ARE TI:TJK TU:TUR TX:TKM UZ:UZB YE:- YM:YEM YS:-",
    "Europe": "AL:ALB AU:AUT BE:- BK:BIH BO:BLR BU:BGR CZ:- DA:DNK E2:- E3:- E4:- EI:IRL EN:EST EZ:CZE FI:FIN FO:FRO "
    "FR:FRA GC:- GE:- GI:GIB GM:DEU GR:GRC HR:HRV HU:HUN IC:ISL IT:ITA KV:- LG:LVA LH:LTU LO:SVK LU:LUX MD:MDA MJ:MNE "
    "MK:MKD MT:MLT NL:NLD NO:NOR PL:POL PO:PRT RB:SRB RO:ROU RS:RUS S8:BEL SI:SVN SP:ESP SR:- SW:SWE SZ:CHE UK:GBR "
    "UP:UKR UR:- YO:- YU:-",
    "Oceania": "AS:AUS FJ:FJI FP:PYF GN:- NC:NCL NH:VUT NZ:NZL PP:PNG BP:SLB TN:TON WS:WSM",
}

#: Code → (region, ISO 3166-1 alpha-3 code or None)
COUNTRIES: dict[str, tuple[str, str | None]] = {
    code: (region, None if iso == "-" else iso)
    for region, listed in _REGIONS.items()
    for code, iso in (pair.split(":") for pair in listed.split())
}
#: Several countries in one row. The USDA has no rows of a member for the same goods and years.
GROUPS = ("BE", "E2", "E3", "E4", "Y2", "ZZ")
