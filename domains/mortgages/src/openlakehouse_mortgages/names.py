"""How the HMDA data divides mortgages, and what each part is called here."""

from __future__ import annotations

from typing import NamedTuple

FIRST_YEAR = 2018  # the service has no year before
LENDERS = 100  # the largest of each year, with two thirds of all records
STATES = {
    "AK": "Alaska",
    "AL": "Alabama",
    "AR": "Arkansas",
    "AZ": "Arizona",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DC": "District of Columbia",
    "DE": "Delaware",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "IA": "Iowa",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "MA": "Massachusetts",
    "MD": "Maryland",
    "ME": "Maine",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MO": "Missouri",
    "MS": "Mississippi",
    "MT": "Montana",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "NE": "Nebraska",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NV": "Nevada",
    "NY": "New York",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "PR": "Puerto Rico",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VA": "Virginia",
    "VT": "Vermont",
    "WA": "Washington",
    "WI": "Wisconsin",
    "WV": "West Virginia",
    "WY": "Wyoming",
}

# What the lender did: 1 made the loan, 2 said yes, but the applicant did not take it, 3 said no, 4 the applicant
# withdrew, 5 papers were missing, 6 bought the loan from another lender, 7 and 8 no and yes to a request before a
# home was found. Shares of "no" are of 1, 2 and 3: the applications that were decided.
ACTIONS = "1,2,3,4,5,6,7,8"


class Split(NamedTuple):
    name: str
    groups: dict[str, str]  # value of the service: name


_LIENS = {"First Lien": "", "Subordinate Lien": ", second loan on the home"}
_KINDS = {
    "Conventional": "Conventional",
    "FHA": "FHA (Federal Housing Administration)",
    "VA": "VA (for veterans)",
    "FSA/RHS": "USDA (for the countryside)",
}
_HOMES = {
    "Single Family (1-4 Units):Site-Built": "House with 1 to 4 homes",
    "Single Family (1-4 Units):Manufactured": "Mobile home",
    "Multifamily:Site-Built": "Building with 5 or more homes",
    "Multifamily:Manufactured": "Park of mobile homes",
}
PURCHASE, REFINANCE, CASH_OUT, IMPROVEMENT = "1", "31", "32", "2"
SPLITS: dict[str, Split] = {
    "loan_purposes": Split(
        "Purpose",
        {
            PURCHASE: "Buying a home",
            REFINANCE: "Refinancing",
            CASH_OUT: "Refinancing with cash out",
            IMPROVEMENT: "Home improvement",
            "4": "Other purpose",
            "5": "Purpose not given",
        },
    ),
    "loan_products": Split("Kind of loan", {f"{k}:{x}": n + m for x, m in _LIENS.items() for k, n in _KINDS.items()}),
    "dwelling_categories": Split("Kind of home", _HOMES),
    "races": Split(
        "Race",
        {
            "White": "White",
            "Black or African American": "Black or African American",
            "Asian": "Asian",
            "American Indian or Alaska Native": "American Indian or Alaska Native",
            "Native Hawaiian or Other Pacific Islander": "Native Hawaiian or other Pacific Islander",
            "2 or more minority races": "Two or more minority races",
            "Joint": "White and another race",
            "Free Form Text Only": "Written in own words",
            "Race Not Available": "Not given",
        },
    ),
    "ethnicities": Split(
        "Ethnicity",
        {
            "Hispanic or Latino": "Hispanic or Latino",
            "Not Hispanic or Latino": "Not Hispanic or Latino",
            "Joint": "One of two is Hispanic or Latino",
            "Free Form Text Only": "Written in own words",
            "Ethnicity Not Available": "Not given",
        },
    ),
    "sexes": Split(
        "Sex", {"Male": "Men", "Female": "Women", "Joint": "A man and a woman", "Sex Not Available": "Not given"}
    ),
}
BY_PURPOSE = "loan_purposes"
