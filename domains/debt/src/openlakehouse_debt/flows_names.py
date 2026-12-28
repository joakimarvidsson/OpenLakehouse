"""What the lines of the Daily Treasury Statement are about.

The Treasury renames its lines every few years: "Social Security Benefits (EFT)" is "SSA - Benefits Payments" since July
2021, and until February 2023 wage taxes, company taxes and excises were one line. The themes here stay the same."""

from __future__ import annotations

import re

IN, OUT = "Deposits", "Withdrawals"
FINANCING, OTHER = "Borrowing and transfers", "Other"
# Lines that are no income and no spending: new debt, debt paid back, and money moved between accounts
_MOVED = (
    r"^Public Debt Cash|^Transfers? (from|to) |^Sub-Total|\(Table V\)|^Short-Term Cash|"
    r"^Unclassified - (Deposits|Withdrawals)$|TT&L|^Transfer"
)
# The first that fits counts. Direction, theme, and words in the line
_THEMES: tuple[tuple[str, str, str], ...] = (
    (
        IN,
        "Income and payroll taxes",
        r"FTD's Received|Withheld|Corporate Income|"
        r"Individual Income and Empl|Corporation Income|Railroad (Unemp|Retire).*Tax",
    ),
    (IN, "Customs duties", r"Customs"),
    (
        IN,
        "Excise, estate and other taxes",
        r"Excise|Estate and Gift|Estate & Gift|^Taxes - |IRS Collected|Collected by IRS",
    ),
    (IN, "Federal Reserve earnings", r"Federal Reserve Earnings"),
    (IN, "Medicare premiums", r"Medicare Premiums|HHS - Medicare"),
    (IN, "Unemployment insurance", r"Unemploy|^Deposits by States"),
    (IN, "Student loans and education", r"Education"),
    (IN, "Postal service", r"Postal|USPS"),
    (OUT, "Tax refunds", r"Tax Refund|Refunds"),
    (OUT, "Interest on the debt", r"Interest on Treasury Sec"),
    (OUT, "Social Security", r"Social Security Benefits|SSA - Benefits"),
    (OUT, "Medicare", r"Medicare|Suppl?e? Med|Hospital Insr"),
    (OUT, "Medicaid", r"Medicaid"),
    (
        OUT,
        "Health",
        r"^HHS - (Nat|Health|Centers|Food|Public|Ind|Marketplace|Strat|Agency|Subst)|"
        r"Health and Human Services Grants|Marketplace",
    ),
    (OUT, "Unemployment insurance", r"Unemployment Insurance|DOL - Unemploy|^Unemployment"),
    (OUT, "Defense", r"Defense Vendor|^DoD|\(DoD\)|^Dept of Defense|Military (Active|Retire)|^Defense"),
    (OUT, "Veterans", r"Veteran|^VA - "),
    (
        OUT,
        "Federal salaries and pensions",
        r"Federal Salaries|Civil Serv|Federal Employee|Railroad Retire|^OPM|Thrift Savings",
    ),
    (OUT, "Food aid and farms", r"Nutrition|SNAP|Nutri|Commodity Credit|Agricultur|USDA|Crop Ins|Farm|Food Stamp"),
    (OUT, "Income support", r"Supplemental Security|Security Income|Needy Families|Children|Payments to States|Child"),
    (OUT, "Education", r"Education"),
    (OUT, "Housing", r"Housing|HUD"),
    (OUT, "Transport", r"^DOT|Highway|Transit|Transportation|Aviation|Railroad Admin"),
    (
        OUT,
        "Pandemic and bank rescues",
        r"Coronavirus|Economic Impact|Small Business|TARP|GSE Invest|"
        r"Deposit Insurance|FDIC|Emergency Rental|Capital Purchase|Paycheck|Airline|Exchange Stabil",
    ),
    # 1 to 3 billion dollars a month, and up to 51 since May 2026: it pays back the tariffs that the Supreme Court ended
    (OUT, "Customs refunds and border agency", r"Customs (&|and) Border|^Customs"),
    (OUT, "Homeland security and justice", r"^DHS|Homeland|Justice|DOJ|Emergency Prep|Immigration|Coast Guard"),
    (OUT, "Foreign aid and foreign affairs", r"Internat|^IAP|State Department|Foreign|Dept of State|Interntl|Monetary"),
    (OUT, "Energy and environment", r"Energy|Environment|EPA|Interior|Water|Engineers"),
    (OUT, "Postal service", r"Postal|USPS"),
)
THEMES = tuple((way, theme) for way, theme, _ in _THEMES)
_RULES = tuple((way, theme, re.compile(words, re.I)) for way, theme, words in _THEMES)
_MOVES = re.compile(_MOVED, re.I)


def theme(direction: str, item: str) -> str:
    if _MOVES.search(item):
        return FINANCING
    return next((name for way, name, words in _RULES if way == direction and words.search(item)), OTHER)
