"""The nine divisions of the Census Bureau and their states. The FHFA has an index for each division, state and city."""

from __future__ import annotations

DIVISIONS = {
    "DV_NE": "CT MA ME NH RI VT",
    "DV_MA": "NJ NY PA",
    "DV_ENC": "IL IN MI OH WI",
    "DV_WNC": "IA KS MN MO ND NE SD",
    "DV_SA": "DC DE FL GA MD NC SC VA WV",
    "DV_ESC": "AL KY MS TN",
    "DV_WSC": "AR LA OK TX",
    "DV_MT": "AZ CO ID MT NM NV UT WY",
    "DV_PAC": "AK CA HI OR WA",
}
DIVISION_OF = {state: division for division, states in DIVISIONS.items() for state in states.split()}
