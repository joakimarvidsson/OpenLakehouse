import numpy as np
import pandas as pd
import pytest
from ml_testutil import synthetic_features
from openlakehouse_ml.metrics import information_coefficients, predictions_hash, regression_metrics
from openlakehouse_ml.models import DEFAULTS, FAMILIES, fit, parse_hyperparams, pip_requirements
from openlakehouse_ml.pipelines import train_tabular, validate_inference, validate_train


def _data():
    df = synthetic_features(n_symbols=5, n_days=60).dropna(subset=["target_ret_fwd_5d"])
    X = df[["close", "ret_1d", "vol_20d"]]
    return X, df["target_ret_fwd_5d"].to_numpy(), df


@pytest.mark.parametrize("family", [f for f in FAMILIES if f != "tabicl"])  # see test_foundation
def test_training_is_deterministic(family):
    X, y, _ = _data()
    hp = parse_hyperparams(family, {"num_boost_round": 30} if family in ("lightgbm", "xgboost") else None)
    if family == "catboost":
        hp = parse_hyperparams(family, {"iterations": 40})
    if family == "random-forest":
        hp = parse_hyperparams(family, {"n_estimators": 20})
    a = fit(family, X, y, hp, seed=3).predict(X)
    b = fit(family, X, y, hp, seed=3).predict(X)
    assert predictions_hash(a) == predictions_hash(b)
    assert np.isfinite(a).all() and a.shape == (len(X),)
    # The models learn the signal (target = 0.8*ret_1d - 0.3*vol_20d + noise).
    assert np.corrcoef(a, y)[0, 1] > 0.4


def test_seed_changes_stochastic_models():
    X, y, _ = _data()
    hp = parse_hyperparams("random-forest", {"n_estimators": 10, "max_features": 0.5})
    assert predictions_hash(fit("random-forest", X, y, hp, 1).predict(X)) != predictions_hash(
        fit("random-forest", X, y, hp, 2).predict(X)
    )


@pytest.mark.parametrize(
    ("family", "raw", "msg"),
    [
        ("nope", None, "model_family"),
        ("lightgbm", "{not json", "not valid JSON"),
        ("lightgbm", "[1, 2]", "JSON object"),
        ("lightgbm", '{"boosting": "dart"}', "unknown hyperparameters"),
        ("lightgbm", '{"num_leaves": "many"}', "invalid type"),
        ("lightgbm", '{"num_leaves": 3.5}', "invalid type"),
        ("sklearn-linear", '{"fit_intercept": 1}', "invalid type"),
        ("xgboost", '{"learning_rate": -1}', "non-negative"),
        ("catboost", '{"depth": true}', "invalid type"),
        ("pytorch-mlp", '{"device": "tpu"}', "device must be one of"),
        ("pytorch-mlp", '{"epochs": 0}', "at least 1"),
        ("pytorch-mlp", '{"hidden_layers": 50}', "at most 8"),
        ("pytorch-mlp", '{"dropout": 0.1}', "unknown hyperparameters"),
    ],
)
def test_hyperparams_are_validated(family, raw, msg):
    with pytest.raises(ValueError, match=msg):
        parse_hyperparams(family, raw)


def test_hyperparams_merge_over_defaults():
    hp = parse_hyperparams("lightgbm", '{"num_leaves": 7}')
    assert hp["num_leaves"] == 7 and hp["num_boost_round"] == DEFAULTS["lightgbm"]["num_boost_round"]
    assert parse_hyperparams("sklearn-linear", "") == DEFAULTS["sklearn-linear"]


def test_pip_requirements_are_pinned():
    for fam in FAMILIES:
        assert all("==" in r for r in pip_requirements(fam))


def test_metrics():
    t = pd.Series(["d1"] * 4 + ["d2"] * 4)
    y = np.array([1.0, 2, 3, 4, 4, 3, 2, 1])
    p = np.array([0.1, 0.2, 0.3, 0.4, 0.1, 0.2, 0.3, 0.4])
    ic = information_coefficients(t, y, p)
    assert ic.to_dict() == {"d1": pytest.approx(1.0), "d2": pytest.approx(-1.0)}
    m = regression_metrics(y, p, t, prefix="test_")
    assert m["test_ic_mean"] == pytest.approx(0.0) and m["test_ic_periods"] == 2
    assert m["test_hit_rate"] == 1.0  # all signs positive
    assert m["test_rmse"] > 0
    assert predictions_hash(np.array([0.0])) == predictions_hash(np.array([-0.0]))


BASE = {p.name: p.default for p in train_tabular.params}


@pytest.mark.parametrize(
    ("change", "msg"),
    [
        ({"feature_table": "nodot"}, "feature_table"),
        ({"feature_table": "a.b; drop"}, "feature_table"),
        ({"target": "x y"}, "target"),
        ({"target": "trade_date"}, "target cannot be"),
        ({"features": "ret_1d,target_ret_fwd_5d"}, "target cannot be a feature"),
        ({"features": "ret_1d,1bad"}, "invalid column"),
        ({"model_name": "Bad-Name"}, "model_name"),
        ({"model_family": "svm"}, "model_family"),
        ({"hyperparams": '{"x": 1}'}, "unknown hyperparameters"),
        ({"test_fraction": 1.5}, "test_fraction"),
        ({"embargo": -2}, "embargo"),
        ({"snapshot_id": -5}, "snapshot_id"),
    ],
)
def test_train_params_are_validated_at_submit(change, msg):
    with pytest.raises(ValueError, match=msg):
        train_tabular.resolve_params(change)


def test_train_defaults_are_valid():
    p = train_tabular.resolve_params({})
    validate_train(p)
    assert p["target"] == "target_ret_fwd_5d" and p["embargo"] >= 5


@pytest.mark.parametrize(
    ("p", "msg"),
    [
        ({"model_name": "x;", "alias": "champion"}, "model_name"),
        ({"model_name": "m", "alias": "Champ ion"}, "alias"),
        ({"model_name": "m", "alias": "champion", "version": 0}, "version"),
        ({"model_name": "m", "alias": "champion", "since": "yesterday"}, "Invalid isoformat|invalid"),
        ({"model_name": "m", "alias": "champion", "output_table": "x"}, "output_table"),
    ],
)
def test_inference_params_are_validated(p, msg):
    with pytest.raises(ValueError, match=msg):
        validate_inference(p)


def test_pytorch_device_selection(monkeypatch):
    import torch
    from openlakehouse_ml import torch_mlp

    info = torch_mlp.devices()
    assert info["torch"] == torch.__version__ and isinstance(info["devices"], list)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    assert torch_mlp.resolve_device("auto") == "cpu" and torch_mlp.resolve_device("cpu") == "cpu"
    with pytest.raises(ValueError, match="no CUDA GPU"):
        torch_mlp.resolve_device("cuda")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: 1)
    monkeypatch.setattr(torch.cuda, "get_device_name", lambda i: "Fake GPU")
    assert torch_mlp.resolve_device("auto") == "cuda"
    assert torch_mlp.devices()["devices"] == ["Fake GPU"]


def test_pytorch_training_restores_process_settings_and_handles_missing_values():
    import torch

    X, y, _ = _data()
    X = X.copy()
    X.iloc[::7, 1] = np.nan
    before = (torch.get_num_threads(), torch.are_deterministic_algorithms_enabled())
    fm = fit("pytorch-mlp", X, y, parse_hyperparams("pytorch-mlp", {"epochs": 5, "num_threads": 2}), seed=1)
    assert (torch.get_num_threads(), torch.are_deterministic_algorithms_enabled()) == before
    assert fm.info == {"device": "cpu"} and np.isfinite(fm.predict(X)).all()
    # Seeds matter.
    other = fit("pytorch-mlp", X, y, parse_hyperparams("pytorch-mlp", {"epochs": 5}), seed=2).predict(X)
    assert predictions_hash(other) != predictions_hash(fm.predict(X))
