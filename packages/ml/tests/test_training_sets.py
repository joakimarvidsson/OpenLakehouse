"""build_training_set (ADR-0033): point-in-time joins of feature views, leakage guard, rebuilds, validation."""

from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
from pyiceberg.exceptions import NoSuchTableError

DAY = 86400


@pytest.fixture
def control(tmp_path, monkeypatch):
    """A throw-away SQLite control-plane database holding the feature views."""
    from openlakehouse import db
    from openlakehouse.config import get_settings
    from sqlalchemy import BigInteger
    from sqlalchemy.ext.compiler import compiles

    @compiles(BigInteger, "sqlite")
    def _bigint_sqlite(type_, compiler, **kw):
        return "INTEGER"

    monkeypatch.setenv("OLH_DATABASE_URL", f"sqlite:///{tmp_path / 'control.db'}")
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()
    db.Base.metadata.create_all(db.get_engine())
    yield db
    db.get_engine().dispose()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()
    get_settings.cache_clear()


def add_view(control, **kw):
    from openlakehouse.features import check_definition

    d = {"availability_lag_s": 0, "ttl_s": None, **kw}
    check_definition(**d, columns=None)
    with control.session_scope() as s:
        s.add(control.FeatureView(**d, created_by="test"))
        s.commit()


def write(catalog, table: str, df: pd.DataFrame, schema: pa.Schema):
    ns = table.split(".")[0]
    if (ns,) not in catalog.list_namespaces():
        catalog.create_namespace(ns)
    arrow = pa.Table.from_pandas(df, preserve_index=False).cast(schema)
    try:
        tbl = catalog.load_table(table)
        tbl.overwrite(arrow)
    except NoSuchTableError:
        tbl = catalog.create_table(table, schema=schema)
        tbl.append(arrow)
    return catalog.load_table(table).current_snapshot().snapshot_id


@pytest.fixture
def small(catalog, control):
    """Two entities; a daily price view published one day late and a weekly fundamentals view valid 10 days."""
    d = lambda s: dt.date.fromisoformat(s)  # noqa: E731
    write(
        catalog,
        "gld_t.labels",
        pd.DataFrame(
            {
                "symbol": ["A", "A", "A", "B", "B"],
                "trade_date": [d("2024-01-02"), d("2024-01-03"), d("2024-01-20"), d("2024-01-02"), d("2024-01-04")],
                "target_up": [1.0, 0.0, 1.0, 0.0, 1.0],
            }
        ),
        pa.schema([("symbol", pa.string()), ("trade_date", pa.date32()), ("target_up", pa.float64())]),
    )
    write(
        catalog,
        "slv_t.prices",
        pd.DataFrame(
            {
                "ticker": ["A", "A", "A", "B", "B"],
                "day": [d("2024-01-01"), d("2024-01-02"), d("2024-01-03"), d("2024-01-01"), d("2024-01-03")],
                "close": [10.0, 11.0, 12.0, 20.0, 21.0],
                "volume": [100, 110, 120, 200, 210],
            }
        ),
        pa.schema([("ticker", pa.string()), ("day", pa.date32()), ("close", pa.float64()), ("volume", pa.int64())]),
    )
    write(
        catalog,
        "slv_t.fundamentals",
        pd.DataFrame(
            {
                "symbol": ["A", "B"],
                "published_at": [pd.Timestamp("2024-01-01T12:00:00Z"), pd.Timestamp("2024-01-03T00:00:00Z")],
                "pe": [15.0, 30.0],
            }
        ),
        pa.schema([("symbol", pa.string()), ("published_at", pa.timestamp("us", tz="UTC")), ("pe", pa.float64())]),
    )
    add_view(
        control,
        name="px",
        source_table="slv_t.prices",
        entity_column="ticker",
        time_column="day",
        features=["close", "volume"],
        availability_lag_s=DAY,
    )
    add_view(
        control,
        name="fund",
        source_table="slv_t.fundamentals",
        entity_column="symbol",
        time_column="published_at",
        features=["pe"],
        ttl_s=10 * DAY,
    )
    return catalog


def params(**kw):
    return {
        "name": "t1",
        "spine_table": "gld_t.labels",
        "entity_column": "symbol",
        "time_column": "trade_date",
        "labels": "target_up",
        "feature_views": "px,fund",
        "spine_snapshot_id": None,
        **kw,
    }


def run(make_ctx, **kw):
    from openlakehouse_ml.training_sets import build, validate

    p = params(**kw)
    validate(p)
    ctx = make_ctx(p, pipeline="build_training_set")
    return build(ctx), ctx


def test_values_are_the_latest_available_at_each_label_time(small, make_ctx):
    out, ctx = run(make_ctx)
    df = small.load_table("gld_ml.training_t1").scan().to_pandas().sort_values(["symbol", "trade_date"])
    rows = {(r.symbol, r.trade_date.isoformat()): r for r in df.itertuples()}
    # Price of day D is usable from D+1: on 2024-01-02 A sees the 01-01 close, never the same-day 11.0.
    assert rows["A", "2024-01-02"].px__close == 10.0 and rows["A", "2024-01-02"].px__volume == 100.0
    assert rows["A", "2024-01-03"].px__close == 11.0
    assert rows["A", "2024-01-20"].px__close == 12.0  # no TTL on prices: the last one carries forward
    assert rows["B", "2024-01-02"].px__close == 20.0
    assert rows["B", "2024-01-04"].px__close == 21.0
    assert rows["B", "2024-01-02"].px__as_of.date() == dt.date(2024, 1, 1)
    # Fundamentals: A's (published 01-01 12:00) is visible from 01-02, gone after the 10-day TTL;
    # B's is published at 01-03 00:00, so not yet on 01-02.
    assert rows["A", "2024-01-02"].fund__pe == 15.0
    assert np.isnan(rows["A", "2024-01-20"].fund__pe) and pd.isna(rows["A", "2024-01-20"].fund__as_of)
    assert np.isnan(rows["B", "2024-01-02"].fund__pe)
    assert rows["B", "2024-01-04"].fund__pe == 30.0
    summary = json.loads(out.message)
    assert summary["rows"] == 5 and summary["coverage"] == {"px": 1.0, "fund": 0.6}
    assert set(summary["sources"]) == {"gld_t.labels", "slv_t.prices", "slv_t.fundamentals"}
    assert ctx.edges == [(["gld_t.labels", "slv_t.prices", "slv_t.fundamentals"], ["gld_ml.training_t1"])]
    assert all(c["passed"] for c in ctx.checks)
    tbl = small.load_table("gld_ml.training_t1")
    definition = json.loads(tbl.properties["olh.training.definition"])
    assert definition["labels"] == ["target_up"] and [v["name"] for v in definition["views"]] == ["px", "fund"]
    recorded = tbl.current_snapshot().summary.additional_properties["olh.training.sources"]
    assert json.loads(recorded) == summary["sources"]


def test_a_feature_built_from_the_future_never_leaks(catalog, control, make_ctx):
    """The view's value at day d *is* the label of day d; with a one-day lag it can never be joined to day d."""
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2024-01-01", periods=60).date
    y = rng.normal(size=len(days))
    write(
        catalog,
        "gld_t.spine",
        pd.DataFrame({"symbol": "S", "trade_date": days, "target_y": y}),
        pa.schema([("symbol", pa.string()), ("trade_date", pa.date32()), ("target_y", pa.float64())]),
    )
    write(
        catalog,
        "slv_t.leaky",
        pd.DataFrame({"symbol": "S", "trade_date": days, "outcome": y}),
        pa.schema([("symbol", pa.string()), ("trade_date", pa.date32()), ("outcome", pa.float64())]),
    )
    add_view(
        control,
        name="leaky",
        source_table="slv_t.leaky",
        entity_column="symbol",
        time_column="trade_date",
        features=["outcome"],
        availability_lag_s=DAY,
    )
    run(make_ctx, name="t2", spine_table="gld_t.spine", labels="target_y", feature_views="leaky")
    df = catalog.load_table("gld_ml.training_t2").scan().to_pandas().sort_values("trade_date")
    assert not (df["leaky__outcome"] == df["target_y"]).any()
    # What it gets is the previous session's value: exactly the label shifted by one row.
    assert np.allclose(df["leaky__outcome"].to_numpy()[1:], df["target_y"].to_numpy()[:-1])
    assert (pd.to_datetime(df["leaky__as_of"]).dt.date < df["trade_date"]).iloc[1:].all()


def test_rebuild_follows_the_view_and_keeps_history(small, control, make_ctx):
    run(make_ctx)
    first = small.load_table("gld_ml.training_t1").current_snapshot().snapshot_id
    with control.session_scope() as s:
        v = s.query(control.FeatureView).filter_by(name="px").one()
        v.features = ["close"]
        s.commit()
    run(make_ctx, feature_views="px")
    tbl = small.load_table("gld_ml.training_t1")
    cols = tbl.scan().to_arrow().column_names
    assert cols == ["symbol", "trade_date", "target_up", "px__as_of", "px__close"]
    old = tbl.scan(snapshot_id=first).to_arrow()
    assert old.num_rows == 5 and tbl.current_snapshot().snapshot_id != first


def test_train_tabular_takes_a_training_set(catalog, control, feature_table, make_ctx, mlflow_uri):
    from openlakehouse_ml.pipelines import train

    add_view(
        control,
        name="mom",
        source_table=feature_table,
        entity_column="symbol",
        time_column="trade_date",
        features=["ret_1d", "vol_20d"],
    )
    run(
        make_ctx,
        name="t3",
        spine_table=feature_table,
        labels="target_ret_fwd_5d",
        feature_views="mom",
    )
    ctx = make_ctx(
        {
            "feature_table": "gld_ml.training_t3",
            "target": "target_ret_fwd_5d",
            "features": "",
            "time_column": "trade_date",
            "entity_column": "symbol",
            "model_family": "sklearn-linear",
            "hyperparams": "{}",
            "test_fraction": 0.2,
            "embargo": 5,
            "seed": 42,
            "snapshot_id": None,
            "model_name": "ts_model",
            "experiment": "",
            "register": False,
        }
    )
    out = json.loads(train(ctx).message)
    # The as-of timestamps and the label are never inputs; the view's features are.
    assert any(m.endswith("features: ['mom__ret_1d', 'mom__vol_20d']") for _, m in ctx.logs), ctx.logs
    assert out["feature_table"] == "gld_ml.training_t3" and out["test_ic_mean"] > 0.3


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"labels": "up"}, "must start with target_"),
        ({"labels": ""}, "at least one label"),
        ({"labels": "target_up,target_up"}, "listed twice"),
        ({"labels": "target_up", "time_column": "symbol"}, "must differ"),
        ({"feature_views": "px,nope"}, "unknown feature views"),
        ({"feature_views": ""}, "at least one feature view"),
        ({"feature_views": "px,px"}, "listed twice"),
        ({"name": "Bad-Name"}, "name must match"),
        ({"spine_table": "labels"}, "spine_table"),
        ({"spine_snapshot_id": 0}, "positive"),
    ],
)
def test_validation(small, change, error):
    from openlakehouse_ml.training_sets import validate

    with pytest.raises(ValueError, match=error):
        validate(params(**change))


def test_missing_label_column(small, make_ctx):
    with pytest.raises(ValueError, match="no columns"):
        run(make_ctx, labels="target_missing")


def test_view_definition_checks():
    from openlakehouse.features import check_definition

    cols = {"symbol": "string", "trade_date": "date", "close": "double", "name": "string", "target_x": "double"}
    base = dict(
        name="v",
        source_table="a.b",
        entity_column="symbol",
        time_column="trade_date",
        features=["close"],
        availability_lag_s=0,
        ttl_s=None,
    )
    check_definition(**base, columns=cols)
    for change, error in (
        ({"features": ["target_x"]}, "label-like"),
        ({"features": ["symbol"]}, "cannot be features"),
        ({"features": ["name"]}, "numeric"),
        ({"features": ["nope"]}, "has no columns"),
        ({"time_column": "target_x", "features": ["close"]}, "date or timestamp"),
        ({"name": "a__b"}, "cannot contain"),
        ({"availability_lag_s": -1}, "between 0"),
        ({"ttl_s": 0}, "positive"),
        ({"features": []}, "at least one"),
    ):
        with pytest.raises(ValueError, match=error):
            check_definition(**{**base, **change}, columns=cols)
