"""Pandera data contracts of the security flaw tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, nullable=False)
_KEY = pa.Column(str, nullable=False, unique=True)
_CVE = pa.Column(str, pa.Check.str_matches(r"^CVE-\d{4}-\d{4,}$"), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_SCORE = pa.Column(None, pa.Check.in_range(0, 10), nullable=True)
_SHARE = pa.Column(None, pa.Check.in_range(0, 1), nullable=True)
_SEVERITY = pa.Column(str, pa.Check.isin(["CRITICAL", "HIGH", "MEDIUM", "LOW"]), nullable=True)
_COUNTS = {n: _COUNT for n in ("flaws", "critical", "high", "medium", "low", "not_scored", "exploited", "ransomware")}

RULES = {
    "dim_maker": pa.DataFrameSchema({"maker": _KEY, "name": _TEXT, "flaws": _COUNT}),
    "dim_weakness": pa.DataFrameSchema({"weakness": _KEY, "name": _TEXT, "flaws": _COUNT}),
    "dim_flaw": pa.DataFrameSchema(
        {
            "cve_id": pa.Column(str, pa.Check.str_matches(r"^CVE-\d{4}-\d{4,}$"), nullable=False, unique=True),
            "published_on": pa.Column(None, nullable=False),
            "severity": _SEVERITY,
            "score": _SCORE,
            "attack_probability": _SHARE,
            "attack_percentile": _SHARE,
        }
    ),
    "fct_flaw_product": pa.DataFrameSchema(
        {"cve_id": _CVE, "maker": _TEXT, "product": _TEXT}, unique=["cve_id", "maker", "product"]
    ),
    "fct_flaw_weakness": pa.DataFrameSchema({"cve_id": _CVE, "weakness": _TEXT}, unique=["cve_id", "weakness"]),
    "fct_exploited": pa.DataFrameSchema(
        {"cve_id": _KEY, "attack_name": _TEXT, "added_on": pa.Column(None, nullable=False), "severity": _SEVERITY}
    ),
    "fct_month": pa.DataFrameSchema({"month": pa.Column(None, nullable=False, unique=True), **_COUNTS}),
    "fct_maker_year": pa.DataFrameSchema({"maker": _TEXT, **_COUNTS}, unique=["maker", "year"]),
    "fct_weakness_year": pa.DataFrameSchema({"weakness": _TEXT, **_COUNTS}, unique=["weakness", "year"]),
}
