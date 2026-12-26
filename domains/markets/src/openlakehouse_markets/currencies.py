"""The currencies that the European Central Bank publishes a daily rate for, the most traded ones first (roughly the
order of the triennial survey of the Bank for International Settlements), with their name and region."""

from __future__ import annotations

CURRENCIES: dict[str, tuple[str, str]] = {
    "USD": ("US dollar", "Americas"),
    "JPY": ("Japanese yen", "Asia"),
    "GBP": ("Pound sterling", "Europe"),
    "CNY": ("Chinese yuan renminbi", "Asia"),
    "CHF": ("Swiss franc", "Europe"),
    "AUD": ("Australian dollar", "Oceania"),
    "CAD": ("Canadian dollar", "Americas"),
    "HKD": ("Hong Kong dollar", "Asia"),
    "SGD": ("Singapore dollar", "Asia"),
    "INR": ("Indian rupee", "Asia"),
    "KRW": ("South Korean won", "Asia"),
    "SEK": ("Swedish krona", "Europe"),
    "MXN": ("Mexican peso", "Americas"),
    "NZD": ("New Zealand dollar", "Oceania"),
    "NOK": ("Norwegian krone", "Europe"),
    "TRY": ("Turkish lira", "Europe"),
    "BRL": ("Brazilian real", "Americas"),
    "ZAR": ("South African rand", "Africa"),
    "DKK": ("Danish krone", "Europe"),
    "PLN": ("Polish zloty", "Europe"),
    "THB": ("Thai baht", "Asia"),
    "ILS": ("Israeli shekel", "Asia"),
    "IDR": ("Indonesian rupiah", "Asia"),
    "CZK": ("Czech koruna", "Europe"),
    "HUF": ("Hungarian forint", "Europe"),
    "PHP": ("Philippine peso", "Asia"),
    "RON": ("Romanian leu", "Europe"),
    "MYR": ("Malaysian ringgit", "Asia"),
    "ISK": ("Icelandic krona", "Europe"),
}
