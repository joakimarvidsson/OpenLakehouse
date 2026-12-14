"""Online serving (ADR-0036): same predictions as batch_inference, alias resolution, input checks, lookup."""

from __future__ import annotations

import json

import duckdb
import pytest
from openlakehouse_ml.pipelines import batch_inference, score, train, train_tabular
from openlakehouse_ml.serving import ModelServer, ServingError


@pytest.fixture
def trained(make_ctx, feature_table, mlflow_uri, catalog):
    from mlflow import MlflowClient

    params = train_tabular.resolve_params(
        {
            "feature_table": feature_table,
            "model_family": "lightgbm",
            "hyperparams": '{"num_boost_round": 25}',
            "model_name": "unit_model",
        }
    )
    v1 = json.loads(train(make_ctx(params)).message)["model_version"]
    v2 = json.loads(train(make_ctx({**params, "model_family": "sklearn-linear", "hyperparams": "{}"})).message)[
        "model_version"
    ]
    client = MlflowClient(mlflow_uri)
    client.set_registered_model_alias("unit_model", "champion", str(v1))
    score(make_ctx(batch_inference.resolve_params({"model_name": "unit_model"}), "batch_inference"))
    return {"v1": v1, "v2": v2, "client": client, "server": ModelServer(mlflow_uri, max_models=1, alias_ttl_s=0)}


def _reader(catalog, table):
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS lakehouse")
    ns, name = table.split(".")
    con.execute(f"CREATE SCHEMA lakehouse.{ns}")
    arrow = catalog.load_table(table).scan().to_arrow()  # noqa: F841 — referenced by the SQL below
    con.execute(f"CREATE TABLE lakehouse.{ns}.{name} AS SELECT * FROM arrow")

    def read(sql, params):
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]

    return read


def test_instances_match_batch_predictions(trained, catalog, feature_table):
    batch = catalog.load_table("gld_ml.predictions_unit_model").scan().to_arrow().to_pandas()
    feats = catalog.load_table(feature_table).scan().to_arrow().to_pandas()
    rows = feats.merge(batch[["symbol", "trade_date", "prediction"]], on=["symbol", "trade_date"]).head(25)
    srv = trained["server"]
    records = (
        rows[["ret_1d", "vol_20d", "close"]].astype(object).where(rows[["ret_1d", "vol_20d", "close"]].notna(), None)
    )
    out = srv.predict("unit_model", instances=records.to_dict("records"))
    assert out["version"] == trained["v1"] and out["alias"] == "champion"
    got = [p["prediction"] for p in out["predictions"]]
    assert got == pytest.approx(rows["prediction"].tolist(), rel=1e-12, abs=1e-15)
    assert set(out["features"]) <= {"ret_1d", "vol_20d", "close"}


def test_lookup_reads_newest_row_per_entity(trained, catalog, feature_table):
    srv = trained["server"]
    feats = catalog.load_table(feature_table).scan().to_arrow().to_pandas()
    sym = sorted(feats["symbol"].unique())[:2]
    as_of = sorted(feats["trade_date"].unique())[10]
    out = srv.predict("unit_model", entities=sym, as_of=str(as_of), reader=_reader(catalog, feature_table))
    assert [p["symbol"] for p in out["predictions"]] == sym
    assert all(p["trade_date"] <= as_of for p in out["predictions"])
    batch = catalog.load_table("gld_ml.predictions_unit_model").scan().to_arrow().to_pandas()
    for p in out["predictions"]:
        want = batch[(batch.symbol == p["symbol"]) & (batch.trade_date == p["trade_date"])]["prediction"].iloc[0]
        assert p["prediction"] == pytest.approx(want, rel=1e-12, abs=1e-15)
    with pytest.raises(ServingError) as e:
        srv.predict("unit_model", entities=["NOPE"], reader=_reader(catalog, feature_table))
    assert e.value.status == 404


def test_versions_aliases_and_promotion(trained):
    srv = trained["server"]
    inst = [{"ret_1d": 0.01, "vol_20d": 0.2, "close": 100.0}]
    assert srv.predict("unit_model", version=trained["v2"], instances=inst)["alias"] is None
    trained["client"].set_registered_model_alias("unit_model", "champion", str(trained["v2"]))
    assert srv.predict("unit_model", instances=inst)["version"] == trained["v2"]  # alias re-resolved
    assert list(srv._models) == [("unit_model", trained["v2"])]  # max_models=1 evicts the older model
    for kw, status in (
        ({"alias": "nosuch"}, 404),
        ({"version": 99}, 404),
    ):
        with pytest.raises(ServingError) as e:
            srv.predict("unit_model", instances=inst, **kw)
        assert e.value.status == status
    with pytest.raises(ServingError) as e:
        srv.predict("no_such_model", instances=inst)
    assert e.value.status == 404


@pytest.mark.parametrize(
    ("instances", "match"),
    [
        ([], "empty"),
        ([{"ret_1d": 0.1}], "lacks features"),
        ([{"ret_1d": "x", "vol_20d": 0.2, "close": 1.0}], "finite number"),
        ([{"ret_1d": float("nan"), "vol_20d": 0.2, "close": 1.0}], "finite number"),
        ([{"ret_1d": True, "vol_20d": 0.2, "close": 1.0}], "finite number"),
        (["row"], "must be an object"),
    ],
)
def test_instances_are_checked(trained, instances, match):
    with pytest.raises(ServingError, match=match):
        trained["server"].predict("unit_model", version=trained["v1"], instances=instances)


def test_exactly_one_input_form(trained):
    srv = trained["server"]
    with pytest.raises(ServingError, match="exactly one"):
        srv.predict("unit_model")
    with pytest.raises(ServingError, match="exactly one"):
        srv.predict("unit_model", instances=[{}], entities=["A"])
    with pytest.raises(ServingError, match="not available"):
        srv.predict("unit_model", entities=["A"])


def test_lookup_sql_quotes_only_validated_names():
    from openlakehouse_ml.serving import LoadedModel

    m = LoadedModel("m", 1, "r", ["f1"], "gld_x.t", "symbol", "trade_date", None)
    sql = ModelServer.lookup_sql(m)
    assert "lakehouse.gld_x.t" in sql and "$entities" in sql and "$as_of" in sql
    with pytest.raises(ServingError):
        ModelServer.lookup_sql(LoadedModel("m", 1, "r", ['f"; DROP'], "gld_x.t", "symbol", "trade_date", None))
    with pytest.raises(ServingError, match="no feature table"):
        ModelServer.lookup_sql(LoadedModel("m", 1, "r", ["f1"], None, "symbol", "trade_date", None))
