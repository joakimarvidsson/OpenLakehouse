"""Pandera data contracts of the borders tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import BORDERS, STATES

_PORT = pa.Column(str, pa.Check.str_matches(r"^\d{4}$"), nullable=False)
_COUNTRY = pa.Column(str, pa.Check.isin([code for code, _ in BORDERS.values()]), nullable=False)
_STATE = pa.Column(str, pa.Check.isin(list(STATES.values())), nullable=True)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=True)

PORT = pa.DataFrameSchema(
    {
        "port_code": _PORT,
        "port_name": pa.Column(str, nullable=False),
        "state_code": _STATE,
        "country_code": _COUNTRY,
        "latitude": pa.Column(None, pa.Check.in_range(25, 72), nullable=True),
        "longitude": pa.Column(None, pa.Check.in_range(-170, -66), nullable=True),
    },
    unique=["port_code"],
)
SUMMARY = pa.DataFrameSchema(
    {"port_code": _PORT, "country_code": _COUNTRY, "people": _COUNT, "trucks": _COUNT}, unique=["port_code"]
)
PORT_MONTH = pa.DataFrameSchema(
    {"port_code": _PORT, "country_code": _COUNTRY, "people": _COUNT, "trucks": _COUNT}, unique=["port_code", "month"]
)
BORDER_MONTH = pa.DataFrameSchema(
    {"country_code": _COUNTRY, "people": pa.Column(None, pa.Check.gt(0), nullable=False), "trucks": _COUNT},
    unique=["country_code", "month"],
)
BORDER_YEAR = pa.DataFrameSchema(
    {
        "country_code": _COUNTRY,
        "months": pa.Column(None, pa.Check.in_range(1, 12), nullable=False),
        "people": pa.Column(None, pa.Check.gt(0), nullable=False),
    },
    unique=["country_code", "year"],
)
