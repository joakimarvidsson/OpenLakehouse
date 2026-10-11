"""Declarative data-quality checks for pipeline steps, backed by Pandera (ADR-0011).

A step builds a ``pandera.pandas.DataFrameSchema`` and calls :func:`validate`; every column check,
data-type check, uniqueness rule and dataframe-level check becomes one ``QualityResult`` row on the
run (visible in the Data Explorer and the run page), with the number of failing rows as the observed
value. Blocking failures raise :class:`DataQualityError` so nothing is committed.

    schema = pa.DataFrameSchema(
        {"price": pa.Column(float, pa.Check.gt(0), nullable=False)},
        unique=["symbol", "trade_date"],
    )
    validate(ctx, "slv.prices", schema, arrow_table)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd
import pandera.pandas as pa
import pyarrow as pyarrow
from pandera.errors import SchemaErrors

from .pipelines.base import DataQualityError, StepContext


@dataclass(frozen=True)
class CheckResult:
    name: str
    failures: int

    @property
    def passed(self) -> bool:
        return self.failures == 0


def _check_label(c: Any) -> str:
    stats = {k: v for k, v in (getattr(c, "statistics", None) or {}).items() if v is not None}
    args = ", ".join(f"{k}={v}" for k, v in stats.items())
    return f"{c.name}({args})" if args else str(c.name)


def _rules(schema: pa.DataFrameSchema) -> list[tuple[tuple[str | None, str], str]]:
    """Every rule the schema enforces as (match key, display name), in a stable order.

    Match keys mirror Pandera's failure cases: ``(column, "check:<n>")`` for the n-th column check,
    ``(None, "df_check:<n>")`` for dataframe checks, and named keys for the built-in rules.
    """
    out: list[tuple[tuple[str | None, str], str]] = []
    for name, col in schema.columns.items():
        out.append(((name, "present"), f"{name}: present"))
        if col.dtype is not None:
            out.append(((name, "dtype"), f"{name}: dtype {col.dtype}"))
        if not col.nullable:
            out.append(((name, "not_nullable"), f"{name}: not null"))
        if col.unique:
            out.append(((name, "unique"), f"{name}: unique"))
        out.extend(((name, f"check:{i}"), f"{name}: {_check_label(c)}") for i, c in enumerate(col.checks))
    if schema.unique:
        cols = [schema.unique] if isinstance(schema.unique, str) else list(schema.unique)
        out.append(((None, "unique"), f"unique ({', '.join(cols)})"))
    out.extend(((None, f"df_check:{i}"), _check_label(c)) for i, c in enumerate(schema.checks))
    return out


def _key(row: dict[str, Any]) -> tuple[str | None, str]:
    column, check, number = row.get("column"), str(row.get("check")), row.get("check_number")
    has_number = number is not None and not (isinstance(number, float) and pd.isna(number))
    if row.get("schema_context") == "Column":
        if check == "not_nullable":
            return column, "not_nullable"
        if check == "field_uniqueness":
            return column, "unique"
        if check.startswith("dtype("):
            return column, "dtype"
        return column, f"check:{int(number)}" if has_number else check
    if check == "column_in_dataframe":
        return str(row.get("failure_case")), "present"
    if check.startswith("dtype("):
        return column, "dtype"
    if check == "multiple_fields_uniqueness":
        return None, "unique"
    return None, f"df_check:{int(number)}" if has_number else check


def run_checks(schema: pa.DataFrameSchema, df: pd.DataFrame) -> tuple[list[CheckResult], pd.DataFrame]:
    """Validate ``df`` lazily. Returns one result per rule (failing rows per rule) and Pandera's failure cases."""
    failures = pd.DataFrame()
    try:
        schema.validate(df, lazy=True)
    except SchemaErrors as e:
        failures = e.failure_cases
    rows: dict[tuple[str | None, str], set[Any]] = {}
    for i, row in enumerate(failures.to_dict("records")):
        idx = row.get("index")
        rows.setdefault(_key(row), set()).add(i if idx is None or (isinstance(idx, float) and pd.isna(idx)) else idx)
    results = [CheckResult(label, len(rows.pop(key, ()))) for key, label in _rules(schema)]
    # Failures no declared rule accounts for still surface rather than vanish.
    results.extend(CheckResult(f"{col}: {chk}" if col else chk, len(v)) for (col, chk), v in rows.items())
    return results, failures


def validate(
    ctx: StepContext,
    table: str,
    schema: pa.DataFrameSchema,
    data: pyarrow.Table | pd.DataFrame,
    *,
    blocking: bool = True,
) -> list[CheckResult]:
    """Run ``schema`` against ``data``, record every rule on the run, raise if a blocking rule fails."""
    df = data.to_pandas() if isinstance(data, pyarrow.Table) else data
    results, failures = run_checks(schema, df)
    for r in results:
        ctx.quality(table, f"pandera: {r.name}", r.passed, r.failures, 0, warn_only=not blocking)
    bad = [r for r in results if not r.passed]
    if bad:
        sample = failures.head(5).to_dict("records") if not failures.empty else []
        ctx.log(f"Pandera found {sum(r.failures for r in bad)} failing values in {table}; sample: {sample}", "WARN")
        if blocking:
            raise DataQualityError(f"{table}: {len(bad)} data-quality rule(s) failed: {[r.name for r in bad]}")
    return results


__all__ = ["CheckResult", "DataQualityError", "pa", "run_checks", "validate"]
