"""ML pipelines (ADR-0022): ``train_tabular`` and ``batch_inference``.

Both are ordinary platform pipelines, so schedules, retries, backfills, run logs, lineage and the Dagster
executor apply to them unchanged.

``train_tabular`` reads a feature table at an Iceberg snapshot through the platform catalog (Polaris, vended
read credentials), splits it by time with an embargo gap, trains one model family deterministically, logs
parameters, metrics, the model (signature + input example), the dataset inputs (table + snapshot id) and the
code version to MLflow, registers a new model version and points the ``challenger`` alias at it. The feature
snapshot is tagged in Iceberg (``ml_<model>_v<version>``) so snapshot expiry keeps it and the run can be
reproduced from time travel. A yes/no target gives a model of probabilities, and text columns can be features
(ADR-0173, ``tabular``). Promotion to ``champion`` is a separate, audited engineer action in the API.

``batch_inference`` loads ``models:/<name>@<alias>`` (default ``champion``), scores a feature snapshot and
appends the predictions with the model version, MLflow run id and score time to ``gld_ml.predictions_<name>``.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import DEFAULT_TABLE_PROPERTIES, conform, ensure_namespace
from openlakehouse.pipelines.base import DataQualityError, Param, Pipeline, Step, StepContext, StepOutcome
from pyiceberg.exceptions import NoSuchTableError

from . import __version__
from .choose import BEST, choose
from .features import is_text, select_feature_columns
from .foundation import SCORED_ROWS, SHUFFLED_ROWS
from .metrics import by_label, category_metrics, predictions_hash, regression_metrics, yes_no_metrics
from .models import FAMILIES, TASKS, fit, library_versions, log_model, parse_hyperparams
from .serving import text_inputs
from .splits import time_split
from .tabular import (
    OTHER,
    STRONG_LEAD,
    as_label,
    column_shares,
    fit_tabular,
    gives_answer_away,
    labels_of,
    log_tabular,
)
from .tracking import IcebergDatasetSource, code_sha256, configure, experiment_id, git_commit

MODEL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}\.[A-Za-z_][A-Za-z0-9_]{0,127}$")
COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
PREDICTIONS_NAMESPACE = "gld_ml"
DEFAULT_FEATURE_TABLE = "gld_markets.fct_daily_features"


def _tracking_uri() -> str | None:
    return get_settings().mlflow_tracking_uri


def _columns_param(raw: str | None) -> list[str]:
    cols = [c.strip() for c in (raw or "").split(",") if c.strip()]
    for c in cols:
        if not COLUMN_RE.fullmatch(c):
            raise ValueError(f"invalid column name {c!r}")
    return cols


def _row_filter(raw: str | None) -> Any:
    """The rows to read, as a condition of pyiceberg: ``program = '7a' and is_paid_out = true``."""
    from pyiceberg.expressions import AlwaysTrue
    from pyiceberg.expressions.parser import parse

    text = (raw or "").strip()
    if not text:
        return AlwaysTrue()
    if len(text) > 2000:
        raise ValueError("where is longer than 2,000 characters")
    try:
        return parse(text)
    except Exception as e:  # noqa: BLE001 — pyparsing raises its own family of errors
        raise ValueError(
            "where must compare columns with values and join them with and/or, such as "
            "program = '7a' and is_paid_out = true and approved_on < '2017-01-01'"
        ) from e


def predictions_table(model_name: str) -> str:
    return f"{PREDICTIONS_NAMESPACE}.predictions_{model_name}"


# ------------------------------------------------------------------------------------------- validation
def validate_train(p: dict[str, Any]) -> None:
    if not TABLE_RE.fullmatch(p.get("feature_table") or ""):
        raise ValueError("feature_table must be <namespace>.<table>")
    for k in ("target", "time_column", "entity_column"):
        if not COLUMN_RE.fullmatch(p.get(k) or ""):
            raise ValueError(f"{k} must be a column name")
    if p["target"] in (p["time_column"], p["entity_column"]):
        raise ValueError("target cannot be the time or entity column")
    feats = _columns_param(p.get("features"))
    if p["target"] in feats:
        raise ValueError("the target cannot be a feature")
    if not MODEL_NAME_RE.fullmatch(p.get("model_name") or ""):
        raise ValueError("model_name must match ^[a-z][a-z0-9_]{0,47}$ (it names the predictions table)")
    if p.get("model_family") == BEST:
        if (p.get("hyperparams") or "{}").strip() not in ("", "{}"):
            raise ValueError("hyperparams belong to one family; model_family=best compares standard settings")
    else:
        parse_hyperparams(p.get("model_family") or "", p.get("hyperparams"))
    if (p.get("task") or "auto") not in ("auto", *TASKS):
        raise ValueError(f"task must be auto, {' or '.join(TASKS)}")
    _row_filter(p.get("where"))
    if not 0 < float(p["test_fraction"]) < 1:
        raise ValueError("test_fraction must be between 0 and 1 (exclusive)")
    if not 0 <= int(p["embargo"]) <= 366:
        raise ValueError("embargo must be between 0 and 366 periods")
    if p.get("snapshot_id") is not None and int(p["snapshot_id"]) <= 0:
        raise ValueError("snapshot_id must be a positive Iceberg snapshot id")


def validate_inference(p: dict[str, Any]) -> None:
    if not MODEL_NAME_RE.fullmatch(p.get("model_name") or ""):
        raise ValueError("model_name must match ^[a-z][a-z0-9_]{0,47}$")
    if p.get("version") is not None and int(p["version"]) < 1:
        raise ValueError("version must be >= 1")
    if p.get("version") is None and not ALIAS_RE.fullmatch(p.get("alias") or ""):
        raise ValueError("alias must be a lowercase name (e.g. champion)")
    if p.get("feature_table") and not TABLE_RE.fullmatch(p["feature_table"]):
        raise ValueError("feature_table must be <namespace>.<table>")
    if p.get("output_table") and not TABLE_RE.fullmatch(p["output_table"]):
        raise ValueError("output_table must be <namespace>.<table>")
    _row_filter(p.get("where"))
    if p.get("since"):
        dt.date.fromisoformat(p["since"])
    if p.get("snapshot_id") is not None and int(p["snapshot_id"]) <= 0:
        raise ValueError("snapshot_id must be a positive Iceberg snapshot id")


# ------------------------------------------------------------------------------------------- reading
def open_snapshot(ctx: StepContext, table: str, snapshot_id: int | None) -> tuple[Any, int, dict[str, str]]:
    """The table at ``snapshot_id`` (default: current) via the catalog, with the snapshot id used and the
    ``{column: arrow type}`` map of that snapshot's schema."""
    try:
        tbl = ctx.catalog.load_table(table)
    except NoSuchTableError:
        raise ValueError(f"feature table {table} does not exist") from None
    snap = tbl.snapshot_by_id(int(snapshot_id)) if snapshot_id is not None else tbl.current_snapshot()
    if snap is None:
        raise ValueError(
            f"{table} has no snapshot {snapshot_id}" if snapshot_id is not None else f"{table} has no data"
        )
    types = {f.name: str(f.type) for f in tbl.scan(snapshot_id=snap.snapshot_id).projection().as_arrow()}
    return tbl, snap.snapshot_id, types


def read_columns(tbl: Any, snapshot_id: int, columns: list[str], where: str | None) -> pa.Table:
    """The given columns of the rows that match ``where``: wide tables are not read in whole."""
    try:
        return tbl.scan(
            row_filter=_row_filter(where), selected_fields=tuple(dict.fromkeys(columns)), snapshot_id=snapshot_id
        ).to_arrow()
    except (TypeError, ValueError) as e:  # an unknown column, or a value of another type
        if (where or "").strip():
            raise ValueError(f"where does not fit the table: {e}") from e
        raise


def _need_columns(types: dict[str, str], *columns: str) -> None:
    for c in columns:
        if c not in types:
            raise ValueError(f"column {c!r} not in the feature table")


def _inputs(df: pd.DataFrame, features: list[str], text: set[str]) -> pd.DataFrame:
    """The model's inputs: text as it is, everything else (numbers, yes/no) as float64."""
    return pd.DataFrame({c: df[c].astype(object if c in text else "float64") for c in features}, index=df.index)


def _frame(arrow: pa.Table, time_col: str, entity_col: str) -> pd.DataFrame:
    df = arrow.to_pandas()
    # Scan order depends on file layout; sort so training and scoring are deterministic.
    return df.sort_values([time_col, entity_col], kind="mergesort").reset_index(drop=True)


# ------------------------------------------------------------------------------------------- training
_RESULT = {
    "regression": ("test_ic_mean", "test_rmse"),
    "classification": ("test_auc", "test_avg_precision", "test_base_rate", "test_top10_capture"),
    "categories": ("test_accuracy", "test_most_common", "test_top2_accuracy", "test_mean_recall"),
}


def _task(asked: str | None, target: str, arrow_type: str, values: pd.Series) -> str:
    """A yes/no target gives a model of probabilities. A 0/1 number does when asked: it may also be a count. A text
    target gives a model that chooses one of its values, and so does a number when asked: it may be a code."""
    if is_text(arrow_type):
        if (asked or "auto") not in ("auto", "categories"):
            raise ValueError(f"target {target} is text, so the task is categories")
        return "categories"
    if (asked or "auto") == "auto":
        return "classification" if arrow_type == "bool" else "regression"
    if asked == "classification" and not set(pd.unique(values)) <= {0, 1}:
        raise ValueError(f"{target} has values other than 0 and 1, so it is no yes/no question")
    return str(asked)


def _with_labels(ctx: StepContext, table: str, target: str, train_rows: pd.DataFrame, test_rows: pd.DataFrame) -> Any:
    """Both parts with the labels to learn, those of the rows to learn from. Rows with any other are left out."""
    values = train_rows[target].astype(str)
    labels = labels_of(values)
    if any(len(x) > 200 for x in labels):
        raise ValueError(f"{target} has values of more than 200 characters, which are no labels")
    counts = values.value_counts()
    named = [x for x in labels if x != OTHER]
    covered = float(counts.reindex(named).sum() / len(values))
    if not ctx.quality(
        table,
        "a few labels are enough",
        len(labels) >= 2 and covered >= 0.5,
        f"{len(named)} labels in {covered:.0%} of the rows, {len(counts)} different values",
        "at least 2, in half of the rows",
    ):
        raise DataQualityError(
            f"{target} has {len(counts)} different values, and those with enough rows to learn cover {covered:.0%}. "
            "A model can choose one of up to 20 labels: group them in a SQL model first"
        )
    out = []
    for what, rows in (("learn from", train_rows), ("test", test_rows)):
        rows = rows.assign(**{target: as_label(rows[target].astype(str), labels)})
        known = rows[rows[target].notna()]
        if len(known) < len(rows):
            ctx.log(f"{len(rows) - len(known)} rows to {what} have a label that is too rare to learn, left out")
        out.append(known)
    if not ctx.quality(table, "rows to test with a label that was learned", len(out[1]) > 0, len(out[1]), "> 0"):
        raise DataQualityError(f"no row to test has a {target} that the rows to learn from have")
    ctx.log(f"Labels: {', '.join(labels)}")
    return out


def _signature(features: list[str], text: set[str], labels: list[str] | None = None) -> Any:
    from mlflow.models import ModelSignature
    from mlflow.types.schema import ColSpec, Schema

    return ModelSignature(
        Schema([ColSpec("string" if f in text else "double", f, required=f not in text) for f in features]),
        Schema([ColSpec("double", x) for x in labels] if labels else [ColSpec("double")]),
    )


def train(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    s = get_settings()
    family, table, target = p["model_family"], p["feature_table"], p["target"]
    time_col, entity_col, name = p["time_column"], p["entity_column"], p["model_name"]
    seed = int(p["seed"])
    hp = {} if family == BEST else parse_hyperparams(family, p.get("hyperparams"))

    where = (p.get("where") or "").strip()
    tbl, snapshot_id, types = open_snapshot(ctx, table, p.get("snapshot_id"))
    _need_columns(types, time_col, entity_col)
    if target not in types:
        raise ValueError(f"target column {target!r} not in {table}")
    features = select_feature_columns(
        types, target=target, exclude=[time_col, entity_col], requested=_columns_param(p.get("features")) or None
    )
    arrow = read_columns(tbl, snapshot_id, [entity_col, time_col, *features, target], where)
    ctx.log(f"Read {arrow.num_rows} rows of {table} at snapshot {snapshot_id}{f' where {where}' if where else ''}")
    if not p.get("features"):  # a column without any value teaches nothing, and some model families refuse it
        features = [c for c in features if arrow[c].null_count < arrow.num_rows]
        if not features:
            raise ValueError("no feature column has a value")
    df = _frame(arrow, time_col, entity_col)
    labelled = df[df[target].notna()]
    text = {c for c in features if is_text(types[c])}
    task = _task(p.get("task"), target, types[target], labelled[target])
    if not ctx.quality(table, "rows with a label", len(labelled) > 0, len(labelled), "> 0"):
        raise DataQualityError(f"no rows with a non-null {target}")
    split = time_split(labelled, time_col, float(p["test_fraction"]), int(p["embargo"]))
    if not ctx.quality(
        table,
        "train periods end before the embargoed test window",
        split.train_end < split.test_start and len(split.test) > 0,
        f"train ≤ {split.train_end}, test ≥ {split.test_start}",
        f"embargo {split.embargo_periods} periods",
    ):
        raise DataQualityError("invalid time split")
    ctx.log(f"Time split: {split.summary()}; features: {features}")
    yes_no, several = task == "classification", task == "categories"
    if several:
        learn, probe = _with_labels(ctx, table, target, split.train, split.test)
        split = dataclasses.replace(split, train=learn, test=probe)

    kind: Any = object if several else "float64"
    X_tr, y_tr = _inputs(split.train, features, text), split.train[target].to_numpy(kind)
    X_te, y_te = _inputs(split.test, features, text), split.test[target].to_numpy(kind)
    shares, giveaway, labels = {}, None, None
    if yes_no and not ctx.quality(
        table,
        "both yes and no before and after the split",
        len(np.unique(y_tr)) == len(np.unique(y_te)) == 2,
        f"yes: {int(y_tr.sum())} of {len(y_tr)} to learn from, {int(y_te.sum())} of {len(y_te)} to test",
        "some of each",
    ):
        raise DataQualityError(f"{target} has only one answer in the rows to learn from or to test")
    choice = None
    if family == BEST:
        choice = choose(
            split.train,
            lambda rows: _inputs(rows, features, text),
            target,
            time_col,
            text,
            task,
            seed,
            int(p["embargo"]),
            ctx.log,
        )
        family, hp = choice.family, parse_hyperparams(choice.family, None)
        ctx.log(f"The best is {family}: " + ", ".join(f"{k} {v}" for k, v in choice.scores.items()))
        if not ctx.quality(
            table,
            "a model is better than always the average",
            choice.useful,
            f"{family} {choice.scores[family]}, average {choice.scores['average']} ({choice.measure}, lower is better)",
            "lower than the average",
            warn_only=True,
        ):
            ctx.log("No family beats always giving the average, so these columns may say nothing about it.", "WARN")
    reads_rows = family == "tabicl"  # it was trained elsewhere, and answers from a sample of the rows (ADR-0177)
    as_tabular = yes_no or several or bool(text) or reads_rows
    scored = split.test
    if reads_rows and len(y_tr) > 10 * hp["context_rows"]:
        ctx.log(
            f"tabicl reads {hp['context_rows']} of {len(y_tr)} rows. A family that learns from all of them, such as "
            "lightgbm, is usually better with this many."
        )
    if reads_rows and len(scored) > SCORED_ROWS:
        keep = np.sort(np.random.default_rng(seed).choice(len(scored), SCORED_ROWS, replace=False))
        scored, X_te, y_te = scored.iloc[keep], X_te.iloc[keep], y_te[keep]
        ctx.log(f"The result is measured on {SCORED_ROWS} of {len(split.test)} test rows, drawn at random")
    if as_tabular:
        tabular, info = fit_tabular(family, X_tr, y_tr, text, hp, seed, task)
        # A result on the rows it reads would only say that it can look them up.
        pred_tr = None if reads_rows else tabular.predict(None, X_tr)
        pred_te = tabular.predict(None, X_te)
        shares = column_shares(tabular, X_te, y_te, seed, *([SHUFFLED_ROWS] if reads_rows else []))
    else:
        model = fit(family, X_tr, y_tr, hp, seed)
        info = model.info
        pred_tr, pred_te = model.predict(X_tr), model.predict(X_te)
    if several:
        common = dict(zip(tabular.config["labels"], tabular.config["shares"], strict=True))
        metrics = category_metrics(y_te, pred_te, common, "test_")
        if pred_tr is not None:
            metrics |= category_metrics(y_tr, pred_tr, common, "train_")
        labels = by_label(y_te, pred_te)
        for label, r in labels.items():
            ctx.log(f"{label}: {r['found']:.0%} of its {r['rows']} test rows found, right {r['right']:.0%} of the time")
    if yes_no or several:
        if yes_no:
            metrics = yes_no_metrics(y_te, pred_te, "test_")
            if pred_tr is not None:
                metrics |= yes_no_metrics(y_tr, pred_tr, "train_")
            result = metrics["test_auc"]
            giveaway = gives_answer_away(result, shares)
        else:
            result = 1 - metrics["test_log_loss"] / metrics["test_base_log_loss"]
            giveaway = gives_answer_away(result, shares, STRONG_LEAD)
        if not ctx.quality(
            table,
            "no single column gives the answer away",
            giveaway is None,
            f"{giveaway}: {shares[giveaway]:.0%} of a result of {result:.3f}" if giveaway else "none",
            "none",
            warn_only=True,
        ):
            ctx.log(
                f"The model is very good because of {giveaway}. Is that column filled in once the answer is known? "
                "Then leave it out: the model would not have it when it is needed.",
                "WARN",
            )
    else:
        metrics = regression_metrics(y_te, pred_te, scored[time_col], prefix="test_")
        if pred_tr is not None:
            metrics |= regression_metrics(y_tr, pred_tr, split.train[time_col], prefix="train_")
    if shares:
        ctx.log("What the result rests on: " + ", ".join(f"{k} {v:.0%}" for k, v in list(shares.items())[:8]))
    pred_hash = predictions_hash(pred_te)
    ctx.log(f"Metrics: {metrics}; test predictions sha256={pred_hash}")

    import mlflow
    from mlflow.models import infer_signature

    client = configure(_tracking_uri())
    exp_id = experiment_id(client, p.get("experiment") or name)
    source = IcebergDatasetSource(s.catalog, table, snapshot_id)
    code_hash = code_sha256()
    tags = {
        "olh.run_id": ctx.run_id,
        "olh.pipeline": ctx.pipeline,
        "olh.model_name": name,
        "olh.model_family": family,
        "olh.feature_table": table,
        "olh.feature_snapshot_id": str(snapshot_id),
        "olh.dataset_uri": source.uri,
        "olh.code_sha256": code_hash,
        "olh.package_version": __version__,
        "olh.test_predictions_sha256": pred_hash,
        "mlflow.source.name": "openlakehouse_ml.pipelines:train_tabular",
        "mlflow.source.type": "JOB",
    }
    if git_commit():
        tags["mlflow.source.git.commit"] = git_commit()
    params = {
        "feature_table": table,
        "feature_snapshot_id": snapshot_id,
        "target": target,
        "task": task,
        **({"where": where} if where else {}),
        "time_column": time_col,
        "entity_column": entity_col,
        "model_family": family,
        "features": ",".join(features),
        "n_features": len(features),
        "test_fraction": float(p["test_fraction"]),
        "embargo": int(p["embargo"]),
        "seed": seed,
        **{f"hp_{k}": v for k, v in sorted(hp.items())},
        **{f"train_{k}": v for k, v in sorted(info.items())},
        **{k: v for k, v in split.summary().items() if k != "embargo_periods"},
        **{f"lib_{k.replace('-', '_')}": v for k, v in library_versions().items()},
    }
    cols = [entity_col, time_col, *features, target]
    with mlflow.start_run(experiment_id=exp_id, run_name=f"{family}-{ctx.run_id[:8]}", tags=tags) as run:
        mlflow.log_params(params)
        mlflow.log_metrics(metrics)
        for ctx_name, part in (("training", split.train), ("evaluation", split.test)):
            ds = mlflow.data.from_pandas(part[cols], source=source, name=table, targets=target)
            mlflow.log_input(ds, context=ctx_name)
        example = X_tr.dropna().head(5)
        example = example if len(example) else X_tr.head(5)
        if as_tabular:
            logged = log_tabular(tabular, example, _signature(features, text, tabular.config.get("labels")))
        else:
            logged = log_model(model, example, infer_signature(example, model.predict(example)))
        summary = {"features": features, "metrics": metrics, "split": split.summary(), "hyperparams": hp}
        mlflow.log_dict(
            {
                **summary,
                "task": task,
                **({"column_shares": shares} if shares else {}),
                **({"labels": labels} if labels else {}),
                **({"compared": choice.scores, "compared_by": choice.measure} if choice else {}),
            },
            "olh/training_summary.json",
        )
        mlflow_run_id = run.info.run_id

    version = None
    if p.get("register", True):
        mv = mlflow.register_model(
            logged.model_uri,
            name,
            tags={
                "olh.feature_table": table,
                "olh.feature_snapshot_id": str(snapshot_id),
                "olh.entity_column": entity_col,
                "olh.time_column": time_col,
                "olh.target": target,
                "olh.model_family": family,
                "olh.task": task,
                **({"olh.labels": json.dumps(tabular.config["labels"])} if several else {}),
                **({"olh.where": where} if where else {}),
                **({"olh.main_columns": json.dumps(dict(list(shares.items())[:5]))} if shares else {}),
                **({"olh.gives_answer_away": giveaway} if giveaway else {}),
                **({"olh.compared": choice.as_json()} if choice else {}),
                "olh.run_id": ctx.run_id,
            },
        )
        version = int(mv.version)
        client.update_model_version(
            name, mv.version, description=f"{family} on {table}@{snapshot_id} → {target} (platform run {ctx.run_id})"
        )
        client.set_registered_model_alias(name, "challenger", mv.version)
        ctx.log(f"Registered {name} version {version} (alias challenger); MLflow run {mlflow_run_id}")
        _tag_snapshot(ctx, table, snapshot_id, f"ml_{name}_v{version}")
    ctx.lineage([table], [f"models:/{name}/{version}" if version else f"runs:/{mlflow_run_id}/model"])
    return StepOutcome(
        rows_in=arrow.num_rows,
        rows_out=len(split.test),
        snapshot_id=snapshot_id,
        message=json.dumps(
            {
                "mlflow_run_id": mlflow_run_id,
                "model_name": name,
                "model_version": version,
                "feature_table": table,
                "feature_snapshot_id": str(snapshot_id),
                **{k: metrics[k] for k in _RESULT[task]},
                **({"main_columns": dict(list(shares.items())[:5])} if shares else {}),
                **({"gives_answer_away": giveaway} if giveaway else {}),
                **({"model_family": family, "compared": choice.scores} if choice else {}),
            }
        ),
    )


def _tag_snapshot(ctx: StepContext, table: str, snapshot_id: int, tag: str) -> None:
    """Protect the training snapshot from expiry (ADR-0021 keeps tagged snapshots) so it can be re-read."""
    try:
        tbl = ctx.catalog.load_table(table)
        if tag not in tbl.metadata.refs:
            tbl.manage_snapshots().create_tag(snapshot_id, tag).commit()
        ctx.log(f"Tagged {table} snapshot {snapshot_id} as {tag}")
    except Exception as e:  # noqa: BLE001 — reproducibility aid; never fail a finished training on it
        ctx.log(f"Could not tag {table} snapshot {snapshot_id} as {tag}: {e}", "WARN")


# ------------------------------------------------------------------------------------------- inference
def _chosen(chances: pd.DataFrame, best: np.ndarray) -> dict[str, pa.Array]:
    """The most likely label, how likely it is, and all chances as JSON."""
    return {
        "prediction": pa.array(chances.idxmax(axis=1).astype(str).to_numpy(), pa.string()),
        "probability": pa.array(best, pa.float64()),
        "probabilities": pa.array(
            [json.dumps(dict(zip(chances.columns, r, strict=True))) for r in chances.round(6).to_numpy().tolist()],
            pa.string(),
        ),
    }


def score(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    name = p["model_name"]
    client = configure(_tracking_uri())
    import mlflow

    if p.get("version") is not None:
        mv = client.get_model_version(name, str(p["version"]))
        alias = None
    else:
        alias = p["alias"]
        mv = client.get_model_version_by_alias(name, alias)
    version = int(mv.version)
    tags = dict(mv.tags or {})
    table = p.get("feature_table") or tags.get("olh.feature_table") or DEFAULT_FEATURE_TABLE
    time_col = tags.get("olh.time_column", "trade_date")
    entity_col = tags.get("olh.entity_column", "symbol")
    model = mlflow.pyfunc.load_model(f"models:/{name}/{version}")
    schema = model.metadata.get_input_schema()
    if schema is None:
        raise ValueError(f"model {name} v{version} has no input signature")
    features = schema.input_names()
    text = text_inputs(schema)
    ctx.log(f"Loaded {name} version {version}{f' (@{alias})' if alias else ''}, run {mv.run_id}; features {features}")

    tbl, snapshot_id, types = open_snapshot(ctx, table, p.get("snapshot_id"))
    _need_columns(types, time_col, entity_col)
    missing = [c for c in features if c not in types]
    if missing:
        raise ValueError(f"{table} lacks the model's feature columns {missing}")
    arrow = read_columns(tbl, snapshot_id, [entity_col, time_col, *features], p.get("where"))
    df = _frame(arrow, time_col, entity_col)
    if p.get("since"):
        df = df[pd.to_datetime(df[time_col]) >= pd.Timestamp(p["since"])]
    if not ctx.quality(table, "rows to score", len(df) > 0, len(df), "> 0"):
        raise DataQualityError("nothing to score")
    several = tags.get("olh.task") == "categories"
    raw = model.predict(_inputs(df, features, text))
    pred = np.asarray(raw.max(axis=1) if several else raw, dtype="float64").reshape(-1)
    finite = int(np.isfinite(pred).sum())
    if not ctx.quality(table, "predictions are finite", finite == len(pred), finite, len(pred)):
        raise DataQualityError("non-finite predictions")

    now = dt.datetime.now(dt.UTC)
    n = len(df)
    out = pa.table(
        {
            entity_col: pa.array(df[entity_col].to_numpy(), type=arrow.schema.field(entity_col).type),
            time_col: pa.array(df[time_col].to_numpy(), type=arrow.schema.field(time_col).type),
            **(_chosen(raw, pred) if several else {"prediction": pa.array(pred, pa.float64())}),
            "model_name": pa.array([name] * n, pa.string()),
            "model_version": pa.array([version] * n, pa.int64()),
            "model_alias": pa.array([alias] * n, pa.string()),
            "model_run_id": pa.array([mv.run_id] * n, pa.string()),
            "feature_table": pa.array([table] * n, pa.string()),
            "feature_snapshot_id": pa.array([snapshot_id] * n, pa.int64()),
            "scored_at": pa.array([now] * n, pa.timestamp("us", tz="UTC")),
            "olh_run_id": pa.array([ctx.run_id] * n, pa.string()),
        }
    )
    target = p.get("output_table") or predictions_table(name)
    ensure_namespace(ctx.catalog, PREDICTIONS_NAMESPACE, {"comment": "Gold: model outputs (batch inference)"})
    try:
        tbl = ctx.catalog.load_table(target)
    except NoSuchTableError:
        tbl = ctx.catalog.create_table(
            target,
            schema=out.schema,
            properties={**DEFAULT_TABLE_PROPERTIES, "comment": f"Batch predictions of MLflow model {name}"},
        )
    tbl.append(conform(out, tbl), snapshot_properties={"olh.run_id": ctx.run_id, "olh.model": f"{name}/{version}"})
    tbl = ctx.catalog.load_table(target)
    ctx.lineage([table, f"models:/{name}/{version}"], [target])
    ctx.log(f"Appended {n} predictions of {name} v{version} to {target}")
    return StepOutcome(
        rows_in=arrow.num_rows,
        rows_out=n,
        snapshot_id=tbl.current_snapshot().snapshot_id,
        message=json.dumps({"model_name": name, "model_version": version, "table": target, "rows": n}),
    )


train_tabular = Pipeline(
    name="train_tabular",
    title="ML: train a tabular model",
    description="Trains a model of a number, of a yes/no question or of a choice between labels, on a feature table "
    "snapshot with a time-based split and embargo, tracks it in MLflow (params, metrics, model, dataset snapshot, "
    "code version) and registers a new version as 'challenger'.",
    domain="ml",
    params=[
        Param("feature_table", "string", DEFAULT_FEATURE_TABLE, "Feature table <namespace>.<table>"),
        Param("target", "string", "target_ret_fwd_5d", "Label column"),
        Param(
            "features", "string", "", "Comma-separated feature columns, text too (empty: all numeric non-label columns)"
        ),
        Param(
            "task",
            "string",
            "auto",
            "auto (a yes/no target gives probabilities, a text target chooses one of its values), regression, "
            "classification (yes/no) or categories",
        ),
        Param("where", "string", "", "Rows to use, such as program = '7a' and is_paid_out = true (empty: all)"),
        Param("time_column", "string", "trade_date", "Time column for the time-based split"),
        Param("entity_column", "string", "symbol", "Entity column (e.g. symbol)"),
        Param("model_family", "string", "lightgbm", f"One of {', '.join(FAMILIES)}, or best: try them all"),
        Param("hyperparams", "string", "{}", "JSON object of hyperparameters (validated per family)"),
        Param("test_fraction", "number", 0.2, "Share of the most recent time periods used for testing"),
        Param("embargo", "integer", 5, "Time periods dropped between train and test (>= label horizon)"),
        Param("seed", "integer", 42, "Random seed"),
        Param("snapshot_id", "integer", None, "Train on this Iceberg snapshot (time travel); default: current"),
        Param("model_name", "string", "markets_ret5d", "Registered model name (also names the predictions table)"),
        Param("experiment", "string", "", "MLflow experiment (default: the model name)"),
        Param("register", "boolean", True, "Register a model version and set the 'challenger' alias"),
    ],
    validate=validate_train,
    steps=[
        Step(
            "train",
            "Read the snapshot, split by time with embargo, train, evaluate, log to MLflow and register",
            train,
            inputs=[DEFAULT_FEATURE_TABLE],
            outputs=["mlflow model registry"],
        )
    ],
)

batch_inference = Pipeline(
    name="batch_inference",
    title="ML: batch inference",
    description="Scores a feature table snapshot with a registered MLflow model (default alias 'champion') and "
    "appends the predictions to gld_ml.predictions_<model>.",
    domain="ml",
    params=[
        Param("model_name", "string", "markets_ret5d", "Registered model name"),
        Param("alias", "string", "champion", "Model alias to score with"),
        Param("version", "integer", None, "Score with this version instead of the alias"),
        Param("feature_table", "string", "", "Feature table (default: the one the model was trained on)"),
        Param("snapshot_id", "integer", None, "Score this Iceberg snapshot (default: current)"),
        Param("since", "date", "", "Only score rows at or after this date"),
        Param(
            "where",
            "string",
            "",
            "Rows to score, such as program = '7a' (empty: all, also when training left some out)",
        ),
        Param("output_table", "string", "", "Output table (default gld_ml.predictions_<model>)"),
    ],
    validate=validate_inference,
    steps=[
        Step(
            "score",
            "Load the model, score the feature snapshot, append predictions",
            score,
            inputs=["mlflow model registry", DEFAULT_FEATURE_TABLE],
            outputs=[f"{PREDICTIONS_NAMESPACE}.predictions_<model>"],
        )
    ],
)
