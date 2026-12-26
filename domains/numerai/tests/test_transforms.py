"""Medallion SQL and Pandera contracts on small hand-written batches (no catalog needed)."""

from __future__ import annotations

import datetime as dt

import duckdb
import pyarrow as pa
import pytest
from openlakehouse.quality import run_checks
from openlakehouse_numerai.rules import gold_contract, silver_contract
from openlakehouse_numerai.transforms import classify_sql, features_sql, silver_sql

NAMES = ["feature_001", "feature_002"]
T0 = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


def _batch(rows: list[dict]) -> pa.Table:
    """Rows of (id, era, data_type, feature_001, feature_002, target) plus ingestion metadata."""
    base = {
        "id": "n1",
        "era": "2026-01-01",
        "data_type": "train",
        "feature_001": 0.5,
        "feature_002": 0.25,
        "target": 0.5,
    }
    full = []
    for i, r in enumerate(rows):
        row = {**base, **r}
        row.setdefault("_batch_id", "b1")
        row.setdefault("_ingested_at", T0 + dt.timedelta(seconds=i))
        full.append(row)
    return pa.Table.from_pylist(full)


def _classify(rows: list[dict]) -> dict[int, str | None]:
    con = duckdb.connect()
    con.register("batch", _batch(rows))
    out = con.sql(classify_sql(NAMES)).to_arrow_table()
    return dict(enumerate(out.column("_reject_reason").to_pylist()))


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ({"id": " "}, "missing id"),
        ({"era": "1"}, "invalid era"),
        ({"era": None}, "invalid era"),
        ({"data_type": "holdout"}, "unknown data_type"),
        ({"era": "2026-02-30"}, "invalid era"),
        ({"feature_002": float("nan")}, "feature is not a number"),
        ({"feature_001": None, "feature_002": None}, "no features"),
        ({"target": 1.25}, "target outside [0, 1]"),
        ({"target": None}, "missing target on a training row"),
        ({"data_type": "live", "target": 0.5}, "target on a live row"),
    ],
)
def test_each_rule_rejects_its_row(row, reason):
    assert _classify([row])[0] == reason


def test_clean_rows_pass_and_rows_whose_target_is_not_known_yet_pass():
    late = {"era": "2026-01-02", "target": None}
    rows = [{}, {**late, "data_type": "live"}, {**late, "data_type": "validation"}, {"feature_001": None}]
    assert set(_classify(rows).values()) == {None}


def test_a_live_row_gives_way_to_the_validation_row_of_the_same_delivery():
    row = {"id": "n1", "era": "2026-01-02", "_ingested_at": T0}
    rows = [{**row, "data_type": "live", "target": None}, {**row, "data_type": "validation", "target": 0.75}]
    assert [(r["data_type"], r["target"]) for r in _silver(rows).to_pylist()] == [("validation", 0.75)]


def test_a_missing_value_stays_missing_and_does_not_move_the_others():
    values = [0.0, None, 2.0, 4.0]
    feats = _features(_silver([{"id": f"n{i}", "feature_001": v} for i, v in enumerate(values)])).to_pylist()
    assert [r["feature_001"] for r in sorted(feats, key=lambda r: r["id"])] == [0.0, None, 0.5, 1.0]


def test_silver_keeps_the_latest_copy_of_a_redelivered_row():
    rows = [
        {"feature_001": 0.25, "_ingested_at": T0},
        {"feature_001": 0.75, "_ingested_at": T0 + dt.timedelta(hours=1)},
        {"id": "n2"},
    ]
    con = duckdb.connect()
    con.register("batch", _batch(rows))
    con.register("classified", con.sql(classify_sql(NAMES)).to_arrow_table())
    good = con.sql(silver_sql(NAMES)).to_arrow_table().to_pylist()
    assert sorted((r["id"], r["era"]) for r in good) == [("n1", "2026-01-01"), ("n2", "2026-01-01")]
    assert next(r for r in good if r["id"] == "n1")["feature_001"] == 0.75


def test_silver_trims_ids():
    rows = [{"id": " n1 "}]
    con = duckdb.connect()
    con.register("batch", _batch(rows))
    con.register("classified", con.sql(classify_sql(NAMES)).to_arrow_table())
    assert con.sql(silver_sql(NAMES)).to_arrow_table().column("id").to_pylist() == ["n1"]


def _silver(rows: list[dict]) -> pa.Table:
    con = duckdb.connect()
    con.register("batch", _batch(rows))
    con.register("classified", con.sql(classify_sql(NAMES)).to_arrow_table())
    return con.sql(silver_sql(NAMES)).to_arrow_table()


def _features(table: pa.Table) -> pa.Table:
    con = duckdb.connect()
    con.register("silver", table)
    return con.sql(features_sql(NAMES)).to_arrow_table()


def test_features_are_per_era_ranks_in_zero_one():
    rows = [
        {"id": f"n{i}", "era": "2026-01-01", "feature_001": v, "target": 0.5}
        for i, v in enumerate([0.0, 0.25, 0.25, 1.0])
    ]
    rows += [{"id": f"m{i}", "era": "2026-01-02", "feature_001": v, "target": 0.5} for i, v in enumerate([0.5, 0.75])]
    feats = _features(_silver(rows)).to_pylist()
    era1 = sorted(r["feature_001"] for r in feats if r["era"] == "2026-01-01")
    assert era1 == [0.0, 1 / 3, 1 / 3, 1.0]  # ties share a rank
    era2 = sorted(r["feature_001"] for r in feats if r["era"] == "2026-01-02")
    assert era2 == [0.0, 1.0]


def test_ranks_never_depend_on_other_eras():
    base = [
        {"id": f"n{i}", "era": "2026-01-01", "feature_001": v, "target": 0.5} for i, v in enumerate([0.1, 0.9, 0.5])
    ]
    other = [{"id": f"x{i}", "era": "2026-01-02", "feature_001": v, "target": 0.5} for i, v in enumerate([0.0, 1.0])]
    alone = {r["id"]: r["feature_001"] for r in _features(_silver(base)).to_pylist()}
    with_other = {
        r["id"]: r["feature_001"] for r in _features(_silver(base + other)).to_pylist() if r["era"] == "2026-01-01"
    }
    assert alone == with_other


def test_gold_columns_are_features_plus_label_and_keys():
    feats = _features(_silver([{}, {"id": "n2"}]))
    assert feats.schema.names == ["id", "era", "data_type", *NAMES, "target"]


def test_quoted_column_names_are_refused():
    with pytest.raises(ValueError):
        features_sql(['feature"x'])


def test_silver_contract_accepts_clean_data_and_rejects_violations():
    schema = silver_contract(NAMES)
    good = _silver([{}, {"id": "n2", "era": "2026-01-02", "data_type": "live", "target": None}]).to_pandas()
    assert all(r.passed for r in run_checks(schema, good)[0])
    bad = good.copy()
    bad.loc[0, "target"] = 1.5
    assert not all(r.passed for r in run_checks(schema, bad)[0])
    live_with_target = good.copy()
    live_with_target.loc[live_with_target["data_type"] == "live", "target"] = 0.5  # row order is not guaranteed
    results = {r.name: r.passed for r in run_checks(schema, live_with_target)[0]}
    assert results["live rows have no target"] is False


def test_gold_contract_rejects_duplicate_keys():
    feats = _features(_silver([{}, {"id": "n2"}])).to_pandas()
    assert all(r.passed for r in run_checks(gold_contract(NAMES), feats)[0])
    dup = feats.iloc[[0, 0]].reset_index(drop=True)
    assert not all(r.passed for r in run_checks(gold_contract(NAMES), dup)[0])
