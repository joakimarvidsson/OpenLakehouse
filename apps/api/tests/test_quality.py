import pandas as pd
import pyarrow as pa
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.quality import pa as pda
from openlakehouse.quality import run_checks, validate

SCHEMA = pda.DataFrameSchema(
    {
        "sym": pda.Column(str, pda.Check.str_length(min_value=1), nullable=False),
        "px": pda.Column(float, [pda.Check.gt(0), pda.Check.le(100)], nullable=False),
        "u": pda.Column(int, unique=True),
    },
    unique=["sym", "px"],
    checks=[pda.Check(lambda df: df["px"].fillna(0) < 150, name="px_sane")],
)


def results(df):
    return {r.name: r.failures for r in run_checks(SCHEMA, df)[0]}


def test_clean_frame_passes_every_rule():
    r = results(pd.DataFrame({"sym": ["a", "b"], "px": [1.0, 2.0], "u": [1, 2]}))
    assert r and all(v == 0 for v in r.values())
    assert set(r) >= {
        "sym: present",
        "sym: not null",
        "sym: str_length(min_value=1)",
        "px: greater_than(min_value=0)",
        "px: less_than_or_equal_to(max_value=100)",
        "u: unique",
        "unique (sym, px)",
        "px_sane",
    }


def test_failures_are_counted_per_rule():
    df = pd.DataFrame({"sym": ["a", "", None, "a"], "px": [1.0, -1.0, 200.0, 1.0], "u": [1, 1, 2, 3]})
    r = results(df)
    assert r["sym: not null"] == 1
    assert r["sym: str_length(min_value=1)"] == 1
    assert r["px: greater_than(min_value=0)"] == 1
    assert r["px: less_than_or_equal_to(max_value=100)"] == 1
    assert r["u: unique"] == 2
    assert r["unique (sym, px)"] == 2
    assert r["px_sane"] == 1
    assert r["px: not null"] == 0


def test_missing_column_is_reported():
    r = results(pd.DataFrame({"sym": ["a"], "u": [1]}))
    assert r["px: present"] == 1


class FakeCtx:
    def __init__(self):
        self.recorded, self.logs = [], []

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.recorded.append((table, check, passed, observed, warn_only))
        return passed

    def log(self, message, level="INFO"):
        self.logs.append((level, message))


def test_validate_records_and_blocks():
    ctx = FakeCtx()
    good = pa.table({"sym": ["a"], "px": [1.0], "u": [1]})
    validate(ctx, "t", SCHEMA, good)
    assert ctx.recorded and all(r[2] for r in ctx.recorded)
    assert all(r[1].startswith("pandera: ") for r in ctx.recorded)

    bad = pa.table({"sym": ["a"], "px": [-5.0], "u": [1]})
    with pytest.raises(DataQualityError, match="px: greater_than"):
        validate(FakeCtx(), "t", SCHEMA, bad)
    warn_ctx = FakeCtx()
    out = validate(warn_ctx, "t", SCHEMA, bad, blocking=False)
    assert any(not r.passed for r in out)
    assert any(level == "WARN" for level, _ in warn_ctx.logs)
    assert all(r[4] for r in warn_ctx.recorded)
