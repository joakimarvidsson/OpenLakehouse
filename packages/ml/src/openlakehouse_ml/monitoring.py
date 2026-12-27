"""``check_model``: does a model still do well on rows that are newer than all it has seen? (ADR-0179)

A model is trained once, and the world moves on. This pipeline takes the newest rows of the model's feature table and

* measures the model on those whose answer is known by now, and compares its lead over always giving the average with
  the lead that it had when it was tested;
* names the columns whose values have moved away from the rows that it learned from, also before any answer is known;
* lets the newest trained version (``challenger``) answer the same rows, which neither was trained on.

It writes what it finds to ``gld_ml.model_checks`` and ``gld_ml.model_check_columns`` and onto the model version. It
never trains or promotes: that stays with a person.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
from openlakehouse.lakehouse.tables import DEFAULT_TABLE_PROPERTIES, conform, ensure_namespace
from openlakehouse.pipelines.base import Param, Pipeline, Step, StepContext, StepOutcome
from pyiceberg.exceptions import NoSuchTableError

from . import pipelines as ml
from .metrics import always, category_log_loss, yes_no_metrics
from .serving import text_inputs
from .tabular import as_label
from .tracking import configure

NEW_ROWS = 20_000  # newest rows that are looked at, and rows of the training time to compare them with
LEAST_ROWS = 100  # with fewer answers a result is mostly chance
BINS, TOP_VALUES = 10, 20
MOVED = 0.25  # population stability index; above it a column is commonly said to have moved much
LOST = 0.5  # of the lead over always giving the average
LOST_POINTS = 0.05  # or this much of it, which also counts when it never had much
CLEARLY = 0.99  # a smaller difference between two versions is chance

CHECKS = pa.schema(
    [
        pa.field("checked_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("model_name", pa.string(), nullable=False),
        pa.field("model_version", pa.int64(), nullable=False),
        pa.field("status", pa.string(), nullable=False),
        pa.field("advice", pa.string(), nullable=False),
        pa.field("feature_table", pa.string(), nullable=False),
        pa.field("newer_than", pa.string(), nullable=False),
        pa.field("new_rows", pa.int64(), nullable=False),
        pa.field("rows_with_answer", pa.int64(), nullable=False),
        pa.field("measure", pa.string(), nullable=False),
        pa.field("error_when_tested", pa.float64()),
        pa.field("error_now", pa.float64()),
        pa.field("lead_when_tested", pa.float64()),
        pa.field("lead_now", pa.float64()),
        pa.field("auc_when_tested", pa.float64()),
        pa.field("auc_now", pa.float64()),
        pa.field("average_expected", pa.float64()),
        pa.field("average_happened", pa.float64()),
        pa.field("columns_moved", pa.string(), nullable=False),
        pa.field("challenger_version", pa.int64()),
        pa.field("compared_rows", pa.int64()),
        pa.field("compared_error", pa.float64()),
        pa.field("challenger_error", pa.float64()),
        pa.field("olh_run_id", pa.string(), nullable=False),
    ]
)
COLUMNS = pa.schema(
    [
        pa.field("checked_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("model_name", pa.string(), nullable=False),
        pa.field("model_version", pa.int64(), nullable=False),
        pa.field("column_name", pa.string(), nullable=False),
        pa.field("moved_by", pa.float64(), nullable=False),
        pa.field("has_moved", pa.bool_(), nullable=False),
        pa.field("empty_share_before", pa.float64(), nullable=False),
        pa.field("empty_share_now", pa.float64(), nullable=False),
        pa.field("olh_run_id", pa.string(), nullable=False),
    ]
)
COMMENTS = {
    "model_checks": "Checks of registered models on rows that are newer than all they have seen, one row each. The "
    "lead is the share of the error of always giving the average that the model avoids: 0 is no better, 1 is perfect",
    "model_check_columns": "How far the values of each input of a model have moved since the rows it learned from, one "
    "row for each check and column. moved_by is the population stability index: under 0.1 hardly, over 0.25 much",
}


def moved_by(before: pd.Series, now: pd.Series, text: bool) -> float:
    """The population stability index of a column between two sets of rows. An empty value is a value of its own."""

    def shares(s: pd.Series) -> np.ndarray:
        if text:
            place = s.map({v: i for i, v in enumerate(known)}).fillna(len(known)).where(s.notna(), len(known) + 1)
            counts = np.bincount(place.to_numpy("int64"), minlength=len(known) + 2)
        else:
            v = s.to_numpy("float64")
            full = v[~np.isnan(v)]
            place = np.searchsorted(edges, full, side="left")
            counts = np.append(np.bincount(place, minlength=len(edges) + 1), len(v) - len(full))
        # Half a row in every group, so that an empty group does not make the index endless.
        return (counts + 0.5) / (counts.sum() + 0.5 * len(counts))

    if text:
        known = before.value_counts().index[:TOP_VALUES].tolist()
    else:
        v = before.dropna().to_numpy("float64")
        edges = np.unique(np.quantile(v, np.linspace(0, 1, BINS + 1)[1:-1])) if len(v) else np.array([])
    a, b = shares(before), shares(now)
    return float(np.sum((b - a) * np.log(b / a)))


def lead(y: np.ndarray, pred: Any, task: str) -> tuple[float, float]:
    """The error of the predictions, and the share of the error of always giving the average that they avoid."""
    if task == "categories":
        error = category_log_loss(y, pred)
        shares = pd.Series(y).value_counts(normalize=True).to_dict()
        usual = category_log_loss(y, always(shares, len(y)))
        return error, 1 - error / usual if usual > 0 else 0.0
    if task == "classification":
        m = yes_no_metrics(y, pred)
        return m["log_loss"], lead_of(m["log_loss"], y.mean())
    error = float(np.sqrt(np.mean((pred - y) ** 2)))
    usual = float(y.std())
    return error, 1 - (error / usual) ** 2 if usual > 0 else 0.0


def lead_of(log_loss: float, share: float) -> float:
    """For yes/no: always giving the average has the entropy of the share of yes as its error."""
    if not 0 < share < 1:
        return 0.0
    return 1 - log_loss / float(-share * np.log(share) - (1 - share) * np.log(1 - share))


def after(times: pd.Series, moment: str, inclusive: bool = False) -> np.ndarray:
    """Which times are later than ``moment``, a period as the training run wrote it down."""
    if pd.api.types.is_numeric_dtype(times):
        values, limit = times.to_numpy(), float(moment)
    elif isinstance(next(iter(times.dropna()), None), str):
        values, limit = times.astype(str).to_numpy(), moment
    else:
        values = pd.to_datetime(times, utc=True)
        limit = pd.Timestamp(moment)
        limit = limit.tz_localize("UTC") if limit.tzinfo is None else limit.tz_convert("UTC")
    return np.asarray(values >= limit if inclusive else values > limit)


def _params(client: Any, mv: Any) -> dict[str, Any]:
    run = client.get_run(mv.run_id).data
    needed = ("train_end", "test_start", "test_end", "target", "time_column")
    if missing := [k for k in needed if k not in run.params]:
        raise ValueError(f"{mv.name} v{mv.version} was not trained by train_tabular: its run lacks {missing}")
    return {**run.params, "metrics": run.metrics}


def _answers(name: str, version: int, df: pd.DataFrame) -> Any:
    import mlflow

    model = mlflow.pyfunc.load_model(f"models:/{name}/{version}")
    schema = model.metadata.get_input_schema()
    X = ml._inputs(df, schema.input_names(), text_inputs(schema))
    out = model.predict(X)
    # A model that chooses a label gives one column of chances for each.
    return out if isinstance(out, pd.DataFrame) else np.asarray(out, dtype="float64").reshape(-1)


def _truth(rows: pd.DataFrame, target: str, labels: list[str]) -> tuple[pd.DataFrame, np.ndarray]:
    """The rows whose answer is known, with it. For a model that chooses a label: those with one that it learned."""
    rows = rows[rows[target].notna()]
    if not labels:
        return rows, rows[target].to_numpy("float64")
    y = as_label(rows[target].astype(str), labels)
    return rows[y.notna()], y[y.notna()].to_numpy(object)


def _measurable(y: np.ndarray, task: str) -> bool:
    return len(y) >= LEAST_ROWS and (task == "regression" or len(np.unique(y)) >= 2)


def _newest(df: pd.DataFrame, most: int, seed: int = 0) -> pd.DataFrame:
    """At most ``most`` rows drawn at random, in their order."""
    if len(df) <= most:
        return df
    return df.iloc[np.sort(np.random.default_rng(seed).choice(len(df), most, replace=False))]


def _challenger(
    client: Any, name: str, version: int, p: dict[str, Any], df: pd.DataFrame, features: list[str], labels: list[str]
) -> dict[str, Any]:
    """Both versions on rows that neither was trained on. Empty when there is nothing to compare."""
    aliases = client.get_registered_model(name).aliases or {}
    other = aliases.get("challenger")
    if other is None or int(other) == version:
        return {}
    mv = client.get_model_version(name, str(other))
    q = _params(client, mv)
    same = all(q.get(k) == p.get(k) for k in ("target", "time_column", "feature_table", "task"))
    if not same or not set(q["features"].split(",")) <= set(features):
        return {}
    target, time_col = p["target"], p["time_column"]
    rows = df[after(df[time_col], p["test_start"], True) & after(df[time_col], q["test_start"], True)]
    if labels and set(json.loads((mv.tags or {}).get("olh.labels", "[]"))) != set(labels):
        return {}  # they chose from different labels
    rows, y = _truth(_newest(rows[rows[target].notna()], NEW_ROWS), target, labels)
    if not _measurable(y, p["task"]):
        return {}
    mine, theirs = (lead(y, _answers(name, v, rows), p["task"])[0] for v in (version, int(other)))
    return {
        "challenger_version": int(other),
        "compared_rows": len(rows),
        "compared_error": mine,
        "challenger_error": theirs,
    }


def verdict(found: dict[str, Any], moved: list[str]) -> tuple[str, str]:
    """One word for the state of the model, and what to do."""
    better = found.get("challenger_error") is not None and found["challenger_error"] < CLEARLY * found["compared_error"]
    other = f"Version {found.get('challenger_version')} does better on the same {found.get('compared_rows')} rows"
    now, then = found["lead_now"], found["lead_when_tested"]
    if now is not None and then is not None and (now < then - LOST_POINTS or (then > 0 and now < then * (1 - LOST))):
        return (
            "worse",
            f"{_what_changed(found)} {other}: promote it." if better else f"{_what_changed(found)} Train it again.",
        )
    if better:
        return "challenger better", f"{other}. Look at it and promote it."
    if moved:
        known = (
            "It does about as well as when it was tested." if now is not None else "Their answers are not known yet."
        )
        return "inputs moved", f"In the new rows, {', '.join(moved[:5])} moved away from what it learned from. {known}"
    if not found["new_rows"]:
        return "no new rows", "Nothing in the table is newer than the rows it was tested on."
    if now is None:
        return "no answers yet", "The new rows look like the ones it learned from. Their answers are not known yet."
    return "fine", "It does about as well on new rows as when it was tested."


def _what_changed(found: dict[str, Any]) -> str:
    now, then = found["lead_now"], found["lead_when_tested"]
    if now > 0:
        before = f"{max(then, 0):.0%} when tested"
        text = f"On new rows it avoids {now:.0%} of the error of always giving their average, {before}."
    else:
        text = "On new rows it is no better than always giving their average."
    expected, happened, auc = (found.get(k) for k in ("average_expected", "average_happened", "auc_now"))
    if expected is None:  # it chooses a label
        return text
    if auc is None:
        return f"{text} It expected {expected:.4g} on average, and {happened:.4g} came."
    text += f" It expected {expected:.1%} yes, and {happened:.1%} came."
    if auc >= found["auc_when_tested"] - 0.02:
        text += f" It still orders the rows as well as before (AUC {auc:.2f})."
    return text


def check(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    name = p["model_name"]
    client = configure(ml._tracking_uri())
    if p.get("version") is not None:
        mv = client.get_model_version(name, str(p["version"]))
    else:
        mv = client.get_model_version_by_alias(name, p["alias"])
    version, tags, trained = int(mv.version), dict(mv.tags or {}), _params(client, mv)
    table = trained["feature_table"]
    target, time_col, features = trained["target"], trained["time_column"], trained["features"].split(",")
    task = trained.setdefault("task", "regression")
    yes_no, labels = task == "classification", json.loads(tags.get("olh.labels", "[]"))
    where = (p.get("where") or "").strip() or tags.get("olh.where") or ""
    ctx.log(f"Checking {name} version {version} on {table}{f' where {where}' if where else ''}")

    tbl, snapshot_id, types = ml.open_snapshot(ctx, table, None)
    missing = [c for c in (*features, target, time_col) if c not in types]
    if missing:
        raise ValueError(f"{table} no longer has the columns {missing} that the model needs")
    arrow = ml.read_columns(tbl, snapshot_id, [time_col, *features, target], where)
    df = arrow.to_pandas()
    df = df[df[time_col].notna()].sort_values(time_col, kind="mergesort").reset_index(drop=True)
    is_new = after(df[time_col], trained["test_end"])
    learned = _newest(df[~after(df[time_col], trained["train_end"])], NEW_ROWS)
    new = df[is_new]
    known, y = _truth(_newest(new[new[target].notna()], NEW_ROWS), target, labels)
    ctx.log(f"{len(new)} rows are newer than {trained['test_end']}, {int(new[target].notna().sum())} with an answer")

    text = {c for c in features if ml.is_text(types[c])}
    recent = _newest(new, NEW_ROWS)
    drift = {}
    if len(recent) >= LEAST_ROWS and len(learned):
        before, now = ml._inputs(learned, features, text), ml._inputs(recent, features, text)
        drift = {
            c: (moved_by(before[c], now[c], c in text), before[c].isna().mean(), now[c].isna().mean()) for c in features
        }
    moved = [c for c, d in sorted(drift.items(), key=lambda kv: -kv[1][0]) if d[0] > MOVED]

    m = trained["metrics"]
    then = m.get("test_r2")
    if yes_no:
        then = lead_of(m["test_log_loss"], m["test_base_rate"])
    elif labels:
        then = 1 - m["test_log_loss"] / m["test_base_log_loss"]
    found: dict[str, Any] = {
        "new_rows": len(new),
        "rows_with_answer": int(new[target].notna().sum()),
        "measure": "rmse" if task == "regression" else "log_loss",
        "error_when_tested": m.get("test_rmse" if task == "regression" else "test_log_loss"),
        "lead_when_tested": then,
        "auc_when_tested": m.get("test_auc"),
        "error_now": None,
        "lead_now": None,
    }
    if _measurable(y, task):
        pred = _answers(name, version, known)
        found["error_now"], found["lead_now"] = lead(y, pred, task)
        if not labels:
            found["average_expected"], found["average_happened"] = float(pred.mean()), float(y.mean())
        found["auc_now"] = yes_no_metrics(y, pred)["auc"] if yes_no else None
    found |= _challenger(client, name, version, trained, df, features, labels)
    status, advice = verdict(found, moved)
    for what, passed, observed, expected in (
        ("still does well on new rows", status != "worse", _lead_text(found), f"keeps {1 - LOST:.0%} of its lead"),
        ("inputs have not moved", not moved, ", ".join(moved) or "none", f"index under {MOVED}"),
    ):
        ctx.quality(table, what, passed, observed, expected, warn_only=True)
    ctx.log(f"{name} version {version}: {status}. {advice}", "INFO" if status in ("fine", "no new rows") else "WARN")

    now_at = dt.datetime.now(dt.UTC)
    same = {"checked_at": now_at, "model_name": name, "model_version": version, "olh_run_id": ctx.run_id}
    row = {
        **{f.name: None for f in CHECKS},
        **found,
        **same,
        "status": status,
        "advice": advice,
        "feature_table": table,
        "newer_than": trained["test_end"],
        "columns_moved": ", ".join(moved),
    }
    columns = [
        {
            **same,
            "column_name": c,
            "moved_by": d[0],
            "has_moved": d[0] > MOVED,
            "empty_share_before": d[1],
            "empty_share_now": d[2],
        }
        for c, d in drift.items()
    ]
    ensure_namespace(ctx.catalog, ml.PREDICTIONS_NAMESPACE, {"comment": "Gold: model outputs (batch inference)"})
    for short, schema, rows in (("model_check_columns", COLUMNS, columns), ("model_checks", CHECKS, [row])):
        out = _table(ctx, f"{ml.PREDICTIONS_NAMESPACE}.{short}", schema, COMMENTS[short])
        if rows:
            data = conform(pa.Table.from_pylist(rows, schema=schema), out)
            out.append(data, snapshot_properties={"olh.run_id": ctx.run_id})
    told = {"status": status, "advice": advice, "checked_at": now_at.isoformat(timespec="seconds")}
    client.set_model_version_tag(name, str(version), "olh.check", json.dumps(told))
    ctx.lineage([table, f"models:/{name}/{version}"], ["gld_ml.model_checks", "gld_ml.model_check_columns"])
    return StepOutcome(
        rows_in=arrow.num_rows,
        rows_out=1 + len(columns),
        message=json.dumps({"model_name": name, "model_version": version, **told, **found, "columns_moved": moved}),
    )


def _table(ctx: StepContext, name: str, schema: pa.Schema, comment: str) -> Any:
    try:
        return ctx.catalog.load_table(name)
    except NoSuchTableError:
        return ctx.catalog.create_table(name, schema, properties={**DEFAULT_TABLE_PROPERTIES, "comment": comment})


def _lead_text(found: dict[str, Any]) -> str:
    if found["lead_now"] is None:
        return "not measured: too few answers"
    return f"lead {found['lead_now']:.3f}, {found['lead_when_tested'] or 0:.3f} when tested"


def validate(p: dict[str, Any]) -> None:
    ml.validate_inference({**p, "feature_table": "", "output_table": ""})


check_model = Pipeline(
    name="check_model",
    title="ML: check a model on new rows",
    description="Measures a registered model on rows that are newer than all it has seen, names the inputs that have "
    "moved, and compares it with the newest trained version. Writes gld_ml.model_checks. Schedule it after the "
    "pipeline that brings new rows.",
    domain="ml",
    params=[
        Param("model_name", "string", "markets_ret5d", "Registered model name"),
        Param("alias", "string", "champion", "Model alias to check"),
        Param("version", "integer", None, "Check this version instead of the alias"),
        Param("where", "string", "", "Rows to look at (empty: the filter it was trained with)"),
    ],
    validate=validate,
    steps=[
        Step(
            "check",
            "Read the newest rows, let the model answer them, compare, and write down what was found",
            check,
            inputs=["mlflow model registry", ml.DEFAULT_FEATURE_TABLE],
            outputs=["gld_ml.model_checks", "gld_ml.model_check_columns"],
        )
    ],
)
