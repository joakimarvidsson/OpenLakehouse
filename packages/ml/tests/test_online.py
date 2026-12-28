"""The online store (ADR-0258): the same values as a training set, only what changed is written, and a model that
learned from feature views answers from it."""

from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from openlakehouse import online_features as online
from sqlalchemy import select
from test_training_sets import DAY, add_view, control, small, write  # noqa: F401 — fixtures

NOW = dt.datetime(2024, 1, 4, 12, tzinfo=dt.UTC)


@pytest.fixture
def at(monkeypatch):
    """Runs publish_features as if it were this moment."""
    import openlakehouse_ml.online as mod

    def run(make_ctx, when=NOW, **params):
        monkeypatch.setattr(mod, "utcnow", lambda: when)
        p = mod.publish_features.resolve_params(params)
        return json.loads(mod.publish(make_ctx(p, pipeline="publish_features")).message)

    return run


def stored(control, *names, entities=("A", "B"), now=NOW):  # noqa: F811
    with control.session_scope() as db:
        views = [db.scalar(select(control.FeatureView).where(control.FeatureView.name == n)) for n in names]
        return {r["entity"]: r for r in online.read(db, views, list(entities), now)}


def test_the_values_are_those_of_a_training_set(small, control, make_ctx, at):  # noqa: F811
    from openlakehouse_ml.training_sets import build

    done = at(make_ctx, feature_views="px,fund")
    assert done == {"px": {"entities": 2, "changed": 2}, "fund": {"entities": 2, "changed": 2}}
    rows = stored(control, "px", "fund")
    assert rows["A"]["values"] == {"px__close": 12.0, "px__volume": 120, "fund__pe": 15.0}
    assert rows["A"]["event_times"]["px"] == dt.datetime(2024, 1, 3, tzinfo=dt.UTC)
    # A label at the same moment sees the same.
    both = pd.DataFrame({"symbol": ["A", "B"], "at": [NOW, NOW], "target_y": [0.0, 0.0]})
    kinds = pa.schema([("symbol", pa.string()), ("at", pa.timestamp("us", tz="UTC")), ("target_y", pa.float64())])
    write(small, "gld_t.now", both, kinds)
    build(
        make_ctx(
            {
                "name": "now",
                "spine_table": "gld_t.now",
                "entity_column": "symbol",
                "time_column": "at",
                "labels": "target_y",
                "feature_views": "px,fund",
            }
        )
    )
    for r in small.load_table("gld_ml.training_now").scan().to_arrow().to_pylist():
        assert {k: r[k] for k in rows[r["symbol"]]["values"]} == rows[r["symbol"]]["values"]


def test_a_value_waits_for_its_lag_and_ends_with_its_ttl(small, control, make_ctx, at):  # noqa: F811
    at(make_ctx, when=dt.datetime(2024, 1, 2, 12, tzinfo=dt.UTC), feature_views="px,fund")
    early = stored(control, "px", "fund", now=dt.datetime(2024, 1, 2, 12, tzinfo=dt.UTC))
    assert early["A"]["values"]["px__close"] == 10.0  # that of 2 January can be used from the 3rd on
    assert early["B"]["missing"] == ["fund"] and early["B"]["values"]["fund__pe"] is None
    late = stored(control, "px", "fund", now=dt.datetime(2024, 1, 20, tzinfo=dt.UTC))
    assert late["A"]["missing"] == ["fund"] and late["A"]["values"]["px__close"] == 10.0


def test_only_what_changed_is_written_and_what_is_gone_goes(small, control, make_ctx, at):  # noqa: F811
    at(make_ctx, feature_views="px")
    assert at(make_ctx) == {"px": {"entities": 2, "changed": 0}}, "without names: the views that are online"
    prices = small.load_table("slv_t.prices").scan().to_pandas()
    prices = prices[prices["ticker"] == "A"].assign(close=lambda d: d["close"] + 1)
    write(small, "slv_t.prices", prices, small.load_table("slv_t.prices").schema().as_arrow())
    assert at(make_ctx) == {"px": {"entities": 1, "changed": 2}}
    rows = stored(control, "px")
    assert rows["A"]["values"]["px__close"] == 13.0 and rows["B"]["missing"] == ["px"]


def test_nothing_is_online_at_first(small, make_ctx):  # noqa: F811
    import openlakehouse_ml.online as mod

    out = mod.publish(make_ctx({"feature_views": ""}, pipeline="publish_features"))
    assert out.message == "No feature view is online" and out.rows_out == 0
    with pytest.raises(ValueError, match="unknown feature views"):
        mod.validate({"feature_views": "nope"})


def test_values_that_json_cannot_hold():
    table = pa.table(
        {
            "id": pa.array([1, 1, 2, None]),
            "t": pa.array([dt.date(2024, 1, 1), dt.date(2024, 1, 2), dt.date(2024, 1, 1), dt.date(2024, 1, 1)]),
            "x": pa.array([1.0, float("nan"), float("inf"), 5.0]),
            "yes": pa.array([True, False, True, True]),
        }
    )
    spec = {"name": "v", "entity_column": "id", "time_column": "t", "features": ["x", "yes"], "availability_lag_s": 0}
    rows = online.newest(table, spec, NOW)
    assert {k: v[1] for k, v in rows.items()} == {"1": {"x": None, "yes": 0.0}, "2": {"x": None, "yes": 1.0}}


def test_too_many_entities_are_refused(monkeypatch):
    monkeypatch.setattr(online, "MAX_ENTITIES", 2)
    table = pa.table({"id": ["a", "b", "c"], "t": [dt.date(2024, 1, 1)] * 3, "x": [1.0, 2.0, 3.0]})
    spec = {"name": "v", "entity_column": "id", "time_column": "t", "features": ["x"], "availability_lag_s": 0}
    with pytest.raises(ValueError, match="more than 2 entities"):
        online.newest(table, spec, NOW)


def test_a_model_answers_from_the_store():
    from openlakehouse_ml.serving import LoadedModel, ModelServer, ServingError

    class Double:
        def predict(self, df):
            return np.nan_to_num(df["px__close"].to_numpy()) * 2

    server = ModelServer(None)
    model = LoadedModel("m", 1, "r", ["px__close", "fund__pe"], "gld_ml.training_x", "symbol", "day", Double())
    server.load = lambda name, version: model
    asked = []

    def store(views, entities):
        asked.append((views, entities))
        got = {"px__close": 12.0, "fund__pe": None}
        return [
            {"entity": "A", "values": got, "event_times": {"px": NOW}, "missing": ["fund"]},
            {"entity": "Z", "values": dict.fromkeys(got), "event_times": {}, "missing": ["px", "fund"]},
        ][: len(entities)]

    out = server.predict("m", version=1, entities=["A", "Z"], online=store)
    assert out["predictions"] == [{"symbol": "A", "event_times": {"px": NOW}, "prediction": 24.0}]
    assert asked == [(["px", "fund"], ["A", "Z"])]
    with pytest.raises(ServingError, match="None of these"):
        server.predict("m", version=1, entities=["Z"], online=lambda v, e: store(v, ["A", "Z"])[1:])
    model = LoadedModel("m", 1, "r", ["close"], "gld_x.t", "symbol", "day", Double())
    with pytest.raises(ServingError, match="did not learn from feature views"):
        server.predict("m", version=1, entities=["A"], online=store)
