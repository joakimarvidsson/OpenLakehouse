"""What the groups and the things that people own are called, and how the groups are put together."""

from __future__ import annotations

from typing import NamedTuple


class Group(NamedTuple):
    code: str
    grouping: str
    name: str
    about: str
    parts: tuple[str, ...] = ()  # The groups of the source in it. Empty: it is one of them.


GROUPS = (
    Group(
        "All",
        "all",
        "All households",
        "Every household in the USA",
        ("TopPt1", "RemainingTop1", "Next9", "Next40", "Bottom50"),
    ),
    Group("Top1", "wealth", "Top 1%", "The 1% of households with the most wealth", ("TopPt1", "RemainingTop1")),
    Group(
        "Top10", "wealth", "Top 10%", "The 10% of households with the most wealth", ("TopPt1", "RemainingTop1", "Next9")
    ),
    Group("TopPt1", "wealth", "Top 0.1%", "The 0.1% of households with the most wealth"),
    Group("RemainingTop1", "wealth", "99 to 99.9%", "The rest of the top 1%, without the top 0.1%"),
    Group("Next9", "wealth", "90 to 99%", "The rest of the top 10%, without the top 1%"),
    Group("Next40", "wealth", "50 to 90%", "The upper half without the top 10%"),
    Group("Bottom50", "wealth", "Bottom 50%", "The half of households with the least wealth"),
    Group("pct99to100", "income", "Income top 1%", "The 1% of households with the highest income"),
    Group("pct80to99", "income", "Income 80 to 99%", "The fifth with the highest income, without the top 1%"),
    Group("pct60to80", "income", "Income 60 to 80%", "The fourth of five parts by income"),
    Group("pct40to60", "income", "Income 40 to 60%", "The middle fifth by income"),
    Group("pct20to40", "income", "Income 20 to 40%", "The second of five parts by income"),
    Group("pct00to20", "income", "Income bottom 20%", "The fifth with the lowest income"),
    Group("ageunder40", "age", "Under 40", "Households whose reference person is younger than 40"),
    Group("age40to54", "age", "40 to 54", "Households whose reference person is 40 to 54"),
    Group("age55to69", "age", "55 to 69", "Households whose reference person is 55 to 69"),
    Group("age70plus", "age", "70 and older", "Households whose reference person is 70 or older"),
    Group("Silent", "generation", "Silent generation and older", "Born before 1946"),
    Group("BabyBoom", "generation", "Baby boomers", "Born from 1946 to 1964"),
    Group("GenX", "generation", "Generation X", "Born from 1965 to 1980"),
    Group("Millennial", "generation", "Millennials and younger", "Born in 1981 or later"),
    Group("NoHS", "education", "No high school", "Did not finish high school"),
    Group("HS", "education", "High school", "Finished high school"),
    Group("SomeCollege", "education", "Some college", "Went to college without a bachelor's degree"),
    Group("College", "education", "College degree", "Has a bachelor's degree or a higher one"),
    Group("White", "race", "White", "White, as people say of themselves"),
    Group("Black", "race", "Black", "Black or African American, as people say of themselves"),
    Group("Hispanic", "race", "Hispanic", "Hispanic or Latino, as people say of themselves"),
    Group("Other", "race", "Other or several", "Asian and all others, and people of several races"),
)


class Item(NamedTuple):
    code: str
    name: str
    kind: str  # asset or debt
    measure: str  # column of the source
    about: str


# All assets together are the assets, and all debts together the liabilities, of the source.
ITEMS = (
    Item("real_estate", "Homes", "asset", "Real estate", "Homes that the owners live in, and land, at market value"),
    Item(
        "durables",
        "Cars and household goods",
        "asset",
        "Consumer durables",
        "Cars, furniture, appliances and other goods that last",
    ),
    Item(
        "stocks",
        "Stocks and funds",
        "asset",
        "Corporate equities and mutual fund shares",
        "Stocks and mutual funds, without those in pension plans",
    ),
    Item(
        "businesses",
        "Private businesses",
        "asset",
        "Miscellaneous other equity",
        "Companies that are not on a stock exchange, and homes that are rented out",
    ),
    Item(
        "db_pensions",
        "Pensions that are promised",
        "asset",
        "DB pension entitlements",
        "Defined benefit plans: what they will pay in the future, as of now",
    ),
    Item(
        "dc_pensions",
        "Pension accounts",
        "asset",
        "DC pension entitlements",
        "Defined contribution plans such as 401(k) and individual accounts there",
    ),
    Item("deposits", "Bank deposits and cash", "asset", "Deposits", "Accounts, savings and cash"),
    Item("money_funds", "Money market funds", "asset", "Money market fund shares", "Shares of money market funds"),
    Item("bonds", "Bonds", "asset", "Debt securities", "Bonds of the government, states, cities and companies"),
    Item(
        "loans_given", "Loans to others", "asset", "Loans (Assets)", "Loans and mortgages that others owe the household"
    ),
    Item("life_insurance", "Life insurance", "asset", "Life insurance reserves", "What the policies are worth"),
    Item("annuities", "Annuities", "asset", "Annuities", "Contracts with insurers that pay a pension"),
    Item("other_assets", "Other assets", "asset", "Miscellaneous assets", "All other assets"),
    Item("mortgages", "Home mortgages", "debt", "Home mortgages", "Loans on the homes that the owners live in"),
    Item("consumer_credit", "Consumer credit", "debt", "Consumer credit", "Credit cards, student loans and car loans"),
    Item(
        "bank_loans",
        "Other bank loans",
        "debt",
        "Depository institutions loans n.e.c.",
        "Other loans of banks. Can be below zero, because the source works it out as a rest",
    ),
    Item(
        "other_loans",
        "Other loans",
        "debt",
        "Other loans and advances (Liabilities)",
        "Loans of others, such as brokers",
    ),
    Item(
        "premiums",
        "Insurance premiums due",
        "debt",
        "Deferred and unpaid life insurance premiums",
        "Premiums for life insurance that are not paid yet",
    ),
)
TOTALS = {"assets": "Assets", "debts": "Liabilities", "net_worth": "Net worth", "households": "Household count"}
ENTER = ("Minimum Wealth Cutoff", "Minimum Income Cutoff")
