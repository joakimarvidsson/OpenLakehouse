"""What the codes of the FDIC stand for, from its own description of the data."""

CLASSES = {
    "N": "National bank",
    "SM": "State bank, member of the Federal Reserve",
    "NM": "State bank, not a member of the Federal Reserve",
    "SB": "Federal savings bank",
    "SA": "Federal savings association",
    "SI": "State savings bank",
    "SL": "State savings and loan association",
    "OI": "Insured branch of a foreign bank",
    "NC": "Bank or trust company without deposit insurance",
    "NS": "Savings bank without deposit insurance",
    "CU": "Credit union",
}
REGULATORS = {
    "OCC": "Office of the Comptroller of the Currency",
    "FDIC": "Federal Deposit Insurance Corporation",
    "FED": "Federal Reserve",
    "OTS": "Office of Thrift Supervision",
    "STATE": "State",
}
# How the FDIC, or before 1989 the fund for savings institutions, dealt with it.
OUTCOMES = {
    "PA": "Sold with all deposits",
    "PI": "Sold with the insured deposits",
    "P&A": "Sold with deposits",
    "IDT": "Insured deposits moved to another bank",
    "ABT": "Insured deposits and assets moved to another bank",
    "PO": "Depositors were paid out",
    "DINB": "Insured deposits moved to a temporary national bank",
    "MGR": "Taken over by the insurer",
    "A/A": "Kept open with assistance",
    "OBAM": "Kept open with assistance",
    "REP": "Taken over, then sold",
}
# Codes that are no states. All others are among the fifty.
NO_STATES = {
    "DC": "district",
    "AS": "territory",
    "GU": "territory",
    "MP": "territory",
    "PR": "territory",
    "VI": "territory",
    "FM": "associated state",
    "MH": "associated state",
    "PW": "associated state",
}
