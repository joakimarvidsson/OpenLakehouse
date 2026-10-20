"""The synthetic generator is deterministic, has the Numerai-shaped layout, and its committed sample is current."""

from __future__ import annotations

import collections
import importlib.util
from pathlib import Path

import pyarrow as pa
import pytest
from openlakehouse_numerai import synthetic

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _gen(**kw):
    args = {"n_stocks": 12, "n_eras": 10, "n_live_eras": 2, "n_features": 6, "seed": 3}
    args.update(kw)
    return synthetic.generate(**args)


def test_same_arguments_give_identical_tables():
    assert _gen().equals(_gen())
    assert not _gen(seed=4).equals(_gen())


def test_layout_matches_numerai_shape():
    t = _gen(corrupt=False)
    assert t.schema.names == ["id", "era", "data_type", *synthetic.feature_names(6), "target"]
    assert t.schema.field("id").type == pa.string() and t.schema.field("era").type == pa.string()
    assert set(t.column("data_type").to_pylist()) == {"train", "validation", "live"}
    eras = t.column("era").to_pylist()
    assert all(len(e) == 4 and e.isdigit() for e in eras)
    assert sorted(set(eras)) == [f"{i:04d}" for i in range(1, 11)]


def test_features_and_labels_live_on_the_numerai_grid():
    t = _gen(corrupt=False)
    grid = {0.0, 0.25, 0.5, 0.75, 1.0}
    for f in synthetic.feature_names(6):
        values = set(t.column(f).to_pylist())
        assert values <= grid and len(values) > 1
    labels = [v for v in t.column("target").to_pylist() if v is not None]
    assert set(labels) <= grid


def test_live_eras_are_unlabelled_and_labelled_eras_are_not():
    t = _gen(corrupt=False)
    for row in t.to_pylist():
        assert (row["target"] is None) == (row["data_type"] == "live"), row


def test_row_count_is_stocks_times_eras_without_corruption():
    t = _gen(corrupt=False)
    assert t.num_rows == 12 * 10
    counts = collections.Counter(t.column("data_type").to_pylist())
    assert counts["live"] == 2 * 12


def test_corruption_injects_every_kind_of_bad_row():
    clean = _gen(corrupt=False)
    dirty = _gen(corrupt=True)
    assert dirty.num_rows > clean.num_rows
    rows = dirty.to_pylist()
    keys = collections.Counter((r["id"], r["era"]) for r in rows)
    assert any(c > 1 for c in keys.values()), "re-delivered duplicate"
    assert any(r["era"] is None for r in rows), "missing era"
    assert any(r["data_type"] == "holdout" for r in rows), "unknown data type"
    assert any(any(r[f] is not None and not 0 <= r[f] <= 1 for f in synthetic.feature_names(6)) for r in rows), (
        "feature outside [0, 1]"
    )
    assert any(r["data_type"] == "train" and r["target"] is None for r in rows), "labelled row without target"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_stocks": 1},
        {"n_eras": 1},
        {"n_live_eras": 9},  # leaves fewer than two labelled eras
        {"n_features": 0},
        {"n_features": synthetic.MAX_FEATURES + 1},
    ],
)
def test_bad_arguments_are_refused(kwargs):
    with pytest.raises(ValueError):
        _gen(**kwargs)


def test_feature_names_are_zero_padded():
    assert synthetic.feature_names(3) == ["feature_001", "feature_002", "feature_003"]


def test_committed_fixture_matches_the_generator_byte_for_byte():
    spec = importlib.util.spec_from_file_location("generate_fixtures", FIXTURES / "generate_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    committed = (FIXTURES / "numerai_synthetic_sample.csv").read_bytes()
    assert committed == mod.sample_csv_bytes(), (
        "regenerate with: uv run python domains/numerai/fixtures/generate_fixtures.py"
    )
    assert len(committed) < 64 * 1024
