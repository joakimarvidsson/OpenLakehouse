"""Pandera data contracts of the AI model tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, nullable=False)
_KEY = pa.Column(str, nullable=False, unique=True)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_POSITIVE = pa.Column(None, pa.Check.gt(0), nullable=True)
_NOT_NEGATIVE = pa.Column(None, pa.Check.ge(0), nullable=True)
_COUNTRY = pa.Column(str, pa.Check.str_length(3, 3), nullable=True)
_ACCESS = pa.Column(str, pa.Check.isin(["open", "closed", "unknown"]), nullable=False)
_INDEX = pa.Column(None, pa.Check.in_range(0, 400), nullable=False)

MODEL = pa.DataFrameSchema(
    {"model": _KEY, "access": _ACCESS, "country_code": _COUNTRY, "parameters": _POSITIVE, "citations": _NOT_NEGATIVE}
)
ORGANIZATION = pa.DataFrameSchema({"organization": _KEY, "country_code": _COUNTRY, "models": _COUNT})
MODEL_ORGANIZATION = pa.DataFrameSchema({"model": _TEXT, "organization": _TEXT}, unique=["model", "organization"])
HARDWARE = pa.DataFrameSchema({"hardware": _KEY, "best_ops": _POSITIVE, "power_w": _POSITIVE, "price_usd": _POSITIVE})
CLUSTER = pa.DataFrameSchema(
    {
        "cluster": _KEY,
        "country_code": _COUNTRY,
        "latitude": pa.Column(None, pa.Check.in_range(-90, 90), nullable=True),
        "longitude": pa.Column(None, pa.Check.in_range(-180, 180), nullable=True),
        "h100_equivalents": _NOT_NEGATIVE,
    }
)
DATA_CENTER = pa.DataFrameSchema(
    {"data_center": _KEY, "country_code": _COUNTRY, "power_mw": _NOT_NEGATIVE, "cost_bn_usd": _NOT_NEGATIVE}
)
DATA_CENTER_STEP = pa.DataFrameSchema(
    {"data_center": _TEXT, "power_mw": _NOT_NEGATIVE}, unique=["data_center", "seen_on"]
)
DATA_CENTER_MONTH = pa.DataFrameSchema(
    {"month": pa.Column(None, nullable=False, unique=True), "data_centers": _COUNT, "power_mw": _COUNT}
)
CHIP_QUARTER = pa.DataFrameSchema({"chip": _TEXT, "designer": _TEXT, "chips": _COUNT}, unique=["chip", "quarter"])
BENCHMARK = pa.DataFrameSchema(
    {"benchmark": _KEY, "best_score": pa.Column(None, pa.Check.in_range(0, 1), nullable=True), "models": _COUNT}
)
SCORE = pa.DataFrameSchema(
    {
        "benchmark": _TEXT,
        "model_version": _TEXT,
        "score": pa.Column(None, pa.Check.in_range(0, 1), nullable=False),
        "standard_error": _NOT_NEGATIVE,
    },
    unique=["benchmark", "model_version"],
)
CAPABILITY = pa.DataFrameSchema({"model": _KEY, "access": _ACCESS, "capability_index": _INDEX})
FRONTIER_MONTH = pa.DataFrameSchema(
    {"access": _ACCESS, "model": _TEXT, "capability_index": _INDEX}, unique=["month", "access"]
)
TRAINING = pa.DataFrameSchema(
    {"model": _KEY, "compute_flop": _POSITIVE, "cost_usd": _POSITIVE, "training_hours": _POSITIVE}
)
COUNTRY_YEAR = pa.DataFrameSchema(
    {"country_code": pa.Column(str, pa.Check.str_length(3, 3), nullable=False), "models": _COUNT},
    unique=["country_code", "year"],
)
COMPANY = pa.DataFrameSchema({"company": _KEY, "yearly_revenue_usd": _NOT_NEGATIVE, "valuation_usd": _NOT_NEGATIVE})
REPORT = pa.DataFrameSchema(
    {
        "company": _TEXT,
        "measure": pa.Column(
            str,
            pa.Check.isin(["yearly_revenue", "staff", "active_users", "tokens_per_day", "funding", "valuation"]),
            nullable=False,
        ),
        "value": _COUNT,
    },
    unique=["company", "measure", "reported_for", "report_no"],
)
