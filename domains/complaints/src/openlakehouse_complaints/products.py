"""The products that people complain about. The CFPB changed its names in 2017, 2023 and 2026, so each of ours has
all of them. Without that, every comparison over the years would be wrong."""

from __future__ import annotations

# key: (name, what it is in plain words, the names of the CFPB in lower case)
PRODUCTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "credit_reporting": (
        "Credit reporting",
        "What Equifax, Experian, TransUnion and others report about a person's debts and payments",
        (
            "credit reporting",
            "credit reporting or other personal consumer reports",
            "credit reporting, credit repair services, or other personal consumer reports",
        ),
    ),
    "debt_collection": ("Debt collection", "Companies that collect unpaid debts", ("debt collection",)),
    "mortgage": ("Mortgages", "Loans to buy a home, and the companies that manage them", ("mortgage",)),
    "bank_account": (
        "Bank accounts",
        "Checking and savings accounts",
        ("checking or savings account", "bank account or service"),
    ),
    "card": (
        "Credit and prepaid cards",
        "Credit cards of banks and shops, and prepaid, gift and payroll cards. One group, because the CFPB had one "
        "from 2017 to 2023",
        ("credit card", "credit card or prepaid card", "prepaid card"),
    ),
    "money_transfer": (
        "Money transfers and crypto",
        "Transfers, digital wallets and virtual currency",
        ("money transfer, virtual currency, or money service", "money transfers", "virtual currency"),
    ),
    "student_loan": ("Student loans", "Federal and private loans for studies", ("student loan",)),
    "vehicle_loan": (
        "Vehicle loans",
        "Loans and leases for cars. Before 2017 in Personal loans",
        ("vehicle loan or lease",),
    ),
    "personal_loan": (
        "Personal loans",
        "Payday loans, title loans, installment loans and advances. Before 2017 also loans for cars",
        (
            "payday loan, title loan, personal loan, or advance loan",
            "payday loan, title loan, or personal loan",
            "payday loan",
            "consumer loan",
        ),
    ),
    "debt_advice": (
        "Debt and credit advice",
        "Companies that settle debts or repair credit, and other services",
        ("debt or credit management", "other financial service"),
    ),
}
KEY_OF = {name: key for key, (_, _, names) in PRODUCTS.items() for name in names}
