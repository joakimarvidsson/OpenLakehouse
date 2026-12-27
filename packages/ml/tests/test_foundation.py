"""TabICL as a model family (ADR-0177), with a network of the same shape but tiny and without training."""

import hashlib
import json

import httpx
import numpy as np
import pandas as pd
import pytest
from openlakehouse.config import get_settings
from openlakehouse_ml import foundation, pipelines
from openlakehouse_ml.foundation import WEIGHTS, Weights, sample, weights
from openlakehouse_ml.models import FAMILIES, parse_hyperparams
from openlakehouse_ml.pipelines import score, train
from openlakehouse_ml.serving import ModelServer
from test_tabular import batch_inference as inference
from test_tabular import loans, params  # noqa: F401 — a fixture

SHAPE = {
    "num_quantiles": 9, "embed_dim": 8, "col_num_blocks": 1, "col_nhead": 2, "col_num_inds": 4, "col_affine": False,
    "col_feature_group": "same", "col_feature_group_size": 3, "col_target_aware": True,
    "col_ssmax": "qassmax-mlp-elementwise", "row_num_blocks": 1, "row_nhead": 2, "row_num_cls": 2,
    "row_rope_base": 100000, "row_rope_interleaved": False, "icl_num_blocks": 1, "icl_nhead": 2,
    "icl_ssmax": "qassmax-mlp-elementwise", "ff_factor": 2, "dropout": 0.0, "activation": "gelu", "norm_first": True,
}  # fmt: skip


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    """The two files of weights at a mirror. Gives the addresses that were asked for."""
    import torch
    from tabicl._model.tabicl import TabICL

    files, known = {}, {}
    for task, more in (("classification", {"max_classes": 10}), ("regression", {"max_classes": 0})):
        torch.manual_seed(1)
        net = {**SHAPE, **more, "bias_free_ln": task == "regression"}
        path = tmp_path / task
        model = TabICL(**net)
        for values in model.parameters():  # a new network answers the same for every row
            torch.nn.init.normal_(values, std=0.3)
        torch.save({"config": net, "state_dict": model.state_dict()}, path)
        files[WEIGHTS[task].file] = path.read_bytes()
        known[task] = Weights(WEIGHTS[task].file, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(foundation, "WEIGHTS", known)
    monkeypatch.setattr(get_settings(), "tabicl_weights_dir", tmp_path / "weights")
    monkeypatch.setattr(get_settings(), "tabicl_weights_url", "https://mirror.example/tables/")
    asked = []

    def answer(request):
        asked.append(str(request.url))
        body = files.get(request.url.path.removeprefix("/tables/"))
        return httpx.Response(200, content=body) if body else httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(foundation.httpx, "stream", lambda *a, **kw: client.stream(*a, **kw))
    return asked


def test_weights_are_fetched_once_and_only_used_with_the_known_checksum(tiny, tmp_path, monkeypatch):
    path = weights("classification")
    assert path.parent == tmp_path / "weights" and weights("classification") == path
    assert tiny == [f"https://mirror.example/tables/{WEIGHTS['classification'].file}"]
    path.write_bytes(b"x" * path.stat().st_size)  # damaged on disk: fetched again
    weights("classification")
    assert len(tiny) == 2
    other = foundation.WEIGHTS["regression"]
    monkeypatch.setitem(foundation.WEIGHTS, "regression", Weights(other.file, other.size, "0" * 64))
    with pytest.raises(ValueError, match="wrong checksum"):
        weights("regression")
    monkeypatch.setitem(foundation.WEIGHTS, "regression", Weights(other.file, 10, other.sha256))
    with pytest.raises(ValueError, match="wrong checksum"):  # longer than it may be
        weights("regression")
    monkeypatch.setitem(foundation.WEIGHTS, "regression", Weights("gone.ckpt", 10, "0" * 64))
    with pytest.raises(ValueError, match="gone.ckpt.*404.*Or put the file gone.ckpt into"):
        weights("regression")
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # nothing half downloaded stays


def test_the_assistant_knows_the_same_families():
    from openlakehouse.train_plan import FAMILIES as told

    assert told == FAMILIES


def test_the_sample_keeps_both_answers_and_the_order():
    X, y = pd.DataFrame({"a": np.arange(1000.0)}), np.zeros(1000)
    y[777] = 1
    few, answers = sample(X, y, 50, seed=1)
    assert len(few) == len(answers) == 50 and answers.sum() == 1
    assert few["a"].is_monotonic_increasing and (answers == y[few.index]).all()
    assert sample(X, y, 5000, seed=1)[0] is X


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ('{"context_rows": 10}', "between 50 and 50,000"),
        ('{"n_estimators": 100}', "between 1 and 32"),
        ('{"device": "tpu"}', "device must be one of"),
        ('{"learning_rate": 0.1}', "unknown hyperparameters"),
    ],
)
def test_settings_are_checked(raw, why):
    with pytest.raises(ValueError, match=why):
        parse_hyperparams("tabicl", raw)


@pytest.mark.parametrize("target", ["is_failed", "amount_usd"])
def test_a_model_is_logged_with_its_rows_and_weights_and_answers_alike_everywhere(
    make_ctx,
    loans,  # noqa: F811
    mlflow_uri,
    catalog,
    tiny,
    monkeypatch,
    target,
):
    from mlflow import MlflowClient

    monkeypatch.setattr(pipelines, "SCORED_ROWS", 300)
    monkeypatch.setattr(pipelines, "SHUFFLED_ROWS", 60)
    columns = "lender,amount_usd,is_credit_line" if target == "is_failed" else "is_credit_line,failed_01"
    few = '{"context_rows": 200, "num_threads": 1}'
    asked = params(loans, target=target, features=columns, model_family="tabicl", hyperparams=few)
    out = json.loads(train(make_ctx(asked)).message)
    again = json.loads(train(make_ctx(asked)).message)
    client = MlflowClient()
    run, second = client.get_run(out["mlflow_run_id"]), client.get_run(again["mlflow_run_id"])
    hash_of = "olh.test_predictions_sha256"
    assert run.data.tags[hash_of] == second.data.tags[hash_of]
    kind = "classification" if target == "is_failed" else "regression"
    assert run.data.params["train_context_rows"] == "200" and run.data.params["task"] == kind
    assert run.data.params["train_weights_sha256"] == foundation.WEIGHTS[kind].sha256
    # No result on the rows it reads, which would only say that it can look them up.
    assert not [k for k in run.data.metrics if k.startswith("train_")]
    assert ("test_auc" if target == "is_failed" else "test_rmse") in run.data.metrics

    fetched = len(tiny)
    client.set_registered_model_alias("will_it_fail", "champion", str(out["model_version"]))
    score(make_ctx(inference.resolve_params({"model_name": "will_it_fail"})))
    stored = catalog.load_table("gld_ml.predictions_will_it_fail").scan().to_arrow().to_pylist()
    assert len(stored) == 4000 and len({round(r["prediction"], 6) for r in stored}) > 1
    first = min(stored, key=lambda r: r["loan_id"])
    server = ModelServer(mlflow_uri)
    row = next(r for r in catalog.load_table(loans).scan().to_arrow().to_pylist() if r["loan_id"] == first["loan_id"])
    names = columns.split(",")
    instance = {c: float(row[c]) if isinstance(row[c], (bool, int)) else row[c] for c in names}
    served = server.predict("will_it_fail", instances=[instance])
    assert served["predictions"][0]["prediction"] == pytest.approx(first["prediction"], rel=1e-5)
    assert len(tiny) == fetched  # the weights came with the model


def test_a_column_without_values_and_new_text_do_no_harm(tiny):
    from openlakehouse_ml.tabular import fit_tabular

    rng = np.random.default_rng(1)
    X = pd.DataFrame({"empty": np.full(300, np.nan), "size": rng.random(300), "who": rng.choice(["a", "b"], 300)})
    y = (X["size"] > 0.5).to_numpy("float64")
    hp = parse_hyperparams("tabicl", {"num_threads": 1})
    model, info = fit_tabular("tabicl", X, y, {"who"}, hp, 1, "classification")
    assert info["context_rows"] == 300
    p = model.predict(None, pd.DataFrame({"empty": [np.nan, 1.0], "size": [np.nan, 0.3], "who": ["new", None]}))
    assert p.shape == (2,) and ((p >= 0) & (p <= 1)).all()
    assert model.predict(None, X.head(0)).shape == (0,)
