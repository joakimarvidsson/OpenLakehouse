"""Online model serving (ADR-0036): predictions from a registered MLflow model by alias or version.

The same model artefact, input signature and float64 feature frame as ``batch_inference``, so a served
prediction for a row equals the batch prediction for that row. Two input forms:

* ``instances``: feature records supplied by the caller (``[{"ret_1d": 0.01, ...}, ...]``; ``null`` is a
  missing value, passed to the model as NaN like a null in batch scoring);
* ``lookup``: entities (and an optional as-of date): the newest row per entity at or before that date is read
  from the model's feature table (tag ``olh.feature_table``) by a reader the API supplies, which runs as the
  calling user. With the online store (ADR-0258) the newest values of the feature views come from there.

Loaded models are cached per (name, version), the least recently used beyond ``max_models`` evicted; aliases are
re-resolved after ``alias_ttl_s`` so a promotion is picked up without a restart.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from openlakehouse.features import SEPARATOR

from .tracking import configure

TABLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}$")
COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
MAX_INSTANCES = 1000
MAX_ENTITIES = 500


class ServingError(ValueError):
    """A request that cannot be served (unknown model/alias, bad input); maps to HTTP 4xx."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def text_inputs(schema: Any) -> set[str]:
    """The text columns among a model's inputs, from its MLflow signature."""
    from mlflow.types import DataType

    return {c.name for c in schema.inputs if c.type == DataType.string}


@dataclass(frozen=True)
class LoadedModel:
    name: str
    version: int
    run_id: str
    features: list[str]
    feature_table: str | None
    entity_column: str
    time_column: str
    model: Any
    text: frozenset[str] = frozenset()  # features that are text (ADR-0173)
    task: str = "regression"


def _typed(df: pd.DataFrame, m: LoadedModel) -> pd.DataFrame:
    return pd.DataFrame({f: df[f].astype(object if f in m.text else "float64") for f in m.features})


# (sql, params) -> list of row dicts; supplied by the API so lookups run as the caller.
Reader = Callable[[str, dict[str, Any]], list[dict[str, Any]]]
# (views, entities) -> rows of openlakehouse.online_features.read, also as the caller
Online = Callable[[list[str], list[str]], list[dict[str, Any]]]


class ModelServer:
    def __init__(self, tracking_uri: str | None, max_models: int = 4, alias_ttl_s: float = 30.0) -> None:
        self.tracking_uri = tracking_uri
        self.max_models = max_models
        self.alias_ttl_s = alias_ttl_s
        self._lock = threading.Lock()
        self._models: OrderedDict[tuple[str, int], LoadedModel] = OrderedDict()
        self._aliases: dict[tuple[str, str], tuple[float, int]] = {}
        self._client: Any = None

    # ------------------------------------------------------------------ registry
    def _mlflow(self) -> Any:
        if self._client is None:
            self._client = configure(self.tracking_uri)
        return self._client

    def resolve(self, name: str, version: int | None = None, alias: str | None = None) -> int:
        if version is not None:
            return int(version)
        alias = alias or "champion"
        key = (name, alias)
        with self._lock:
            hit = self._aliases.get(key)
            if hit and time.time() - hit[0] < self.alias_ttl_s:
                return hit[1]
        try:
            mv = self._mlflow().get_model_version_by_alias(name, alias)
        except Exception as e:  # noqa: BLE001 — MLflow raises a generic RestException/MlflowException
            raise ServingError(f"Model {name} has no version with alias @{alias}", 404) from e
        v = int(mv.version)
        with self._lock:
            self._aliases[key] = (time.time(), v)
        return v

    def load(self, name: str, version: int) -> LoadedModel:
        key = (name, version)
        with self._lock:
            hit = self._models.get(key)
            if hit is not None:
                self._models.move_to_end(key)
                return hit
        import mlflow

        client = self._mlflow()
        try:
            mv = client.get_model_version(name, str(version))
        except Exception as e:  # noqa: BLE001
            raise ServingError(f"Model {name} has no version {version}", 404) from e
        if getattr(mv, "status", "READY") not in (None, "READY"):
            raise ServingError(f"Model {name} version {version} is not ready ({mv.status})", 409)
        model = mlflow.pyfunc.load_model(f"models:/{name}/{version}")
        schema = model.metadata.get_input_schema()
        if schema is None:
            raise ServingError(f"Model {name} version {version} has no input signature and cannot be served", 409)
        tags = dict(mv.tags or {})
        table = tags.get("olh.feature_table")
        loaded = LoadedModel(
            name=name,
            version=version,
            run_id=mv.run_id,
            features=list(schema.input_names()),
            feature_table=table if table and TABLE_RE.match(table) else None,
            entity_column=tags.get("olh.entity_column", "symbol"),
            time_column=tags.get("olh.time_column", "trade_date"),
            model=model,
            text=frozenset(text_inputs(schema)),
            task=tags.get("olh.task", "regression"),
        )
        with self._lock:
            self._models[key] = loaded
            while len(self._models) > self.max_models:
                self._models.popitem(last=False)
        return loaded

    # ------------------------------------------------------------------ inputs
    @staticmethod
    def frame_from_instances(m: LoadedModel, instances: list[dict[str, Any]]) -> pd.DataFrame:
        if not instances:
            raise ServingError("instances is empty")
        if len(instances) > MAX_INSTANCES:
            raise ServingError(f"At most {MAX_INSTANCES} instances per request")
        rows = []
        for i, inst in enumerate(instances):
            if not isinstance(inst, dict):
                raise ServingError(f"instances[{i}] must be an object of feature values")
            missing = [f for f in m.features if f not in inst]
            if missing:
                raise ServingError(f"instances[{i}] lacks features {missing}")
            row = []
            for f in m.features:
                v = inst[f]
                if f in m.text:
                    if v is not None and not isinstance(v, str):
                        raise ServingError(f"instances[{i}].{f} must be text or null")
                    row.append(v)
                    continue
                if v is None:  # missing value: NaN, exactly what batch scoring passes for a null feature
                    row.append(math.nan)
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                    raise ServingError(f"instances[{i}].{f} must be a finite number or null")
                row.append(float(v))
            rows.append(row)
        return _typed(pd.DataFrame(rows, columns=m.features, dtype=object), m)

    @staticmethod
    def lookup_sql(m: LoadedModel) -> str:
        if m.feature_table is None:
            raise ServingError(f"Model {m.name} v{m.version} records no feature table; send instances instead")
        for c in (m.entity_column, m.time_column, *m.features):
            if not COLUMN_RE.match(c):
                raise ServingError(f"Unsupported column name {c!r} in the model's feature table")
        cols = ", ".join(f'"{c}"' for c in (m.entity_column, m.time_column, *m.features))
        e, t = f'"{m.entity_column}"', f'"{m.time_column}"'
        return (
            f"SELECT {cols} FROM lakehouse.{m.feature_table} "
            f"WHERE list_contains($entities, CAST({e} AS VARCHAR)) "
            f"AND ($as_of IS NULL OR {t} <= CAST($as_of AS DATE)) "
            f"QUALIFY row_number() OVER (PARTITION BY {e} ORDER BY {t} DESC) = 1 ORDER BY {e}"
        )

    # ------------------------------------------------------------------ predict
    def predict(
        self,
        name: str,
        *,
        version: int | None = None,
        alias: str | None = None,
        instances: list[dict[str, Any]] | None = None,
        entities: list[str] | None = None,
        as_of: str | None = None,
        reader: Reader | None = None,
        online: Online | None = None,
    ) -> dict[str, Any]:
        if (instances is None) == (entities is None):
            raise ServingError("Send exactly one of instances or lookup")
        resolved = self.resolve(name, version, alias)
        m = self.load(name, resolved)
        keys: list[dict[str, Any]] = []
        if instances is None and (not entities or len(entities) > MAX_ENTITIES):
            raise ServingError(f"lookup needs 1 to {MAX_ENTITIES} entities")
        if instances is not None:
            df = self.frame_from_instances(m, instances)
        elif online is not None:
            views = [f.split(SEPARATOR, 1)[0] for f in m.features if SEPARATOR in f]
            if len(views) < len(m.features):
                raise ServingError(f"Model {name} v{m.version} did not learn from feature views; leave out online")
            found = online(list(dict.fromkeys(views)), [str(x) for x in entities or []])
            stored = [r for r in found if r["event_times"]]
            if not stored:
                raise ServingError("None of these entities is online", 404)
            keys = [{m.entity_column: r["entity"], "event_times": r["event_times"]} for r in stored]
            df = self.frame_from_instances(m, [r["values"] for r in stored])
        else:
            if reader is None:
                raise ServingError("lookup is not available here", 400)
            rows = reader(self.lookup_sql(m), {"entities": [str(x) for x in entities or []], "as_of": as_of})
            if not rows:
                raise ServingError("No feature rows for those entities at that date", 404)
            df = pd.DataFrame(rows)
            keys = [{m.entity_column: r[m.entity_column], m.time_column: r[m.time_column]} for r in rows]
            df = _typed(df, m)
        t0 = time.perf_counter()
        raw = m.model.predict(df[m.features])
        if not np.isfinite(np.asarray(raw, dtype="float64")).all():
            raise ServingError("The model returned non-finite predictions", 500)
        if m.task == "categories":  # the most likely label, and the chance of each, largest first
            chances = [sorted(r.items(), key=lambda kv: -kv[1]) for r in raw.to_dict("records")]
            said = [{"prediction": c[0][0], "probability": c[0][1], "probabilities": dict(c)} for c in chances]
        else:
            said = [{"prediction": float(v)} for v in np.asarray(raw, dtype="float64").reshape(-1)]
        out = [{**k, **v} for k, v in zip(keys, said, strict=True)] if keys else said
        return {
            "model": name,
            "version": m.version,
            "alias": None if version is not None else (alias or "champion"),
            "run_id": m.run_id,
            "task": m.task,
            "features": m.features,
            "feature_table": m.feature_table,
            "predictions": out,
            "inference_ms": round((time.perf_counter() - t0) * 1000, 3),
        }


_server: ModelServer | None = None
_server_lock = threading.Lock()


def model_server() -> ModelServer:
    """Process-wide server bound to the platform's MLflow (``OLH_MLFLOW_TRACKING_URI``)."""
    global _server
    with _server_lock:
        if _server is None:
            from openlakehouse.config import get_settings

            _server = ModelServer(get_settings().mlflow_tracking_uri)
        return _server
