"""What the short names of the series mean, in plain words."""

from __future__ import annotations

# Key, the OFR's code, name and meaning.
STRATEGIES: list[tuple[str, str, str, str]] = [
    ("equity", "EQUITY", "Equity", "Bets on shares that rise and on shares that fall"),
    ("macro", "MACRO", "Macro", "Bets on interest rates, currencies and economies"),
    ("relative_value", "RV", "Relative value", "Small price gaps between similar securities, with much debt"),
    ("credit", "CREDIT", "Credit", "Bonds and loans of companies, and insurance against their default"),
    ("event_driven", "EVENT", "Event driven", "Mergers, bankruptcies and other events at companies"),
    ("managed_futures", "FUTURES", "Managed futures", "Follows trends with futures, mostly by computer"),
    ("multi_strategy", "MULTI", "Multi-strategy", "Many teams with different strategies in one fund"),
    ("fund_of_funds", "FOF", "Fund of funds", "Invests in other funds"),
    ("other", "OTHER", "Other", "Any other strategy"),
]
ALL_FUNDS = ("all", "All hedge funds", "All large hedge funds together. Never add it to the other strategies")

ASSET_CLASSES: list[tuple[str, str]] = [
    ("EQUITIES", "Shares"),
    ("IRD", "Interest rate derivatives"),
    ("FX", "Currencies"),
    ("CREDIT", "Company bonds, loans and credit derivatives"),
    ("USGOV", "US government debt"),
    ("SOVEREIGN", "Debt of other governments"),
    ("OTHER", "Commodities and others"),
]
LENDERS: list[tuple[str, str]] = [
    ("PRIMEBROKER", "Prime brokers"),
    ("REPO", "Repo"),
    ("OTHERSECURED", "Other loans with collateral"),
]
INVESTORS: list[tuple[str, str]] = [
    ("INVESTORPRIVFUND", "Private funds"),
    ("INVESTORPENSION", "Pension funds"),
    ("INVESTORNONPROF", "Nonprofit organizations"),
    ("INVESTORUSINDV", "US individuals"),
    ("INVESTORNONUS", "Investors outside the US"),
    ("INVESTORFI", "Financial institutions"),
    ("INVESTOMUNI", "State and city governments"),
    ("INVESTOROTHER", "Others"),
]
STRESS: list[tuple[str, str]] = [
    ("EQDOWN20P", "Shares fall 20%"),
    ("EQUP20P", "Shares rise 20%"),
    ("RFUP75BPS", "Interest rates rise 0.75 points"),
    ("RFDOWN75BPS", "Interest rates fall 0.75 points"),
    ("CDSUP250BPS", "Credit spreads rise 2.5 points"),
    ("CDSDOWN250BPS", "Credit spreads fall 2.5 points"),
    ("CURRENCYUP20P", "The fund's currency rises 20%"),
    ("CURRENCYDOWN20P", "The fund's currency falls 20%"),
]
# Key, the OFR's code, name and meaning.
REPO_MARKETS: list[tuple[str, str, str, str]] = [
    ("triparty", "TRIV1", "Tri-party", "Money market funds and others lend cash to dealers. Without the Fed"),
    ("dvp", "DVP", "Cleared DVP", "Loans against one named security, cleared by FICC. Hedge funds borrow here"),
    ("gcf", "GCF", "GCF", "Dealers among each other, against any security of a class, cleared by FICC"),
]
# Kind of part, the OFR's codes and the name. The codes of the terms changed in August 2025.
REPO_PARTS: list[tuple[str, tuple[str, ...], str]] = [
    ("total", ("TOT",), "All"),
    ("collateral", ("T",), "US Treasuries"),
    ("collateral", ("AG",), "Agency bonds"),
    ("collateral", ("CORD",), "Company bonds"),
    ("collateral", ("O",), "Other collateral"),
    ("term", ("OO",), "Overnight"),
    ("term", ("LE30", "B27", "B830"), "2 to 30 days"),
    ("term", ("G30",), "Over 30 days"),
]
MONEY_FUND_ASSETS: list[tuple[str, str]] = [
    ("T", "US Treasuries"),
    ("RP", "Repo"),
    ("AG", "Agency bonds"),
    ("BRA", "Bank deposits and paper"),
    ("OA", "Other assets"),
]
