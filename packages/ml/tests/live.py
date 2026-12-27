"""TabICL with its published weights (ADR-0177) on two real tables that come with scikit-learn. Not part of the suite:
it downloads 225 MB. Run it with ``uv run pytest packages/ml/tests/live.py``; ``live-data.yml`` does so every week."""

import numpy as np
from openlakehouse.config import get_settings
from openlakehouse_ml.models import parse_hyperparams
from openlakehouse_ml.tabular import fit_tabular
from sklearn.datasets import load_breast_cancer, load_diabetes
from sklearn.metrics import r2_score, roc_auc_score


def _halves(data):
    order = np.random.default_rng(1).permutation(len(data.data))
    half = len(order) // 2
    y = data.target.to_numpy("float64")
    return data.data.iloc[order[:half]], y[order[:half]], data.data.iloc[order[half:]], y[order[half:]]


def test_the_published_weights_answer_yes_no_and_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "tabicl_weights_dir", tmp_path)
    hp = parse_hyperparams("tabicl", None)
    for data, task, measure, least in (
        (load_breast_cancer(as_frame=True), "classification", roc_auc_score, 0.98),
        (load_diabetes(as_frame=True), "regression", r2_score, 0.35),
    ):
        X, y, X_new, y_new = _halves(data)
        model, _ = fit_tabular("tabicl", X, y, set(), hp, 1, task)
        reached = measure(y_new, model.predict(None, X_new))
        usual = fit_tabular("lightgbm", X, y, set(), parse_hyperparams("lightgbm", None), 1, task)[0]
        print(f"{task}: {reached:.3f}, lightgbm {measure(y_new, usual.predict(None, X_new)):.3f}")
        assert reached > least
