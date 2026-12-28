"""Machine learning (ADR-0022): experiments, runs and registered models summarised from MLflow, promotion of a
model version to an alias (engineer+, audited), and access to the MLflow UI on the ML origin.

Training and batch inference are pipelines (``train_tabular``, ``batch_inference``) started through
``/api/pipelines/{name}/runs`` like any other.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import ask_model
from ..config import get_settings
from ..db import get_db, session_scope
from ..lakehouse.query import SqlRejected, query_service
from ..ml import COOKIE, COOKIE_PATH, NAME_RE, MlflowRest, mlflow_access, mlflow_health, model_summary, run_summary
from ..security import (
    ML_TOKEN_TYPE,
    Analyst,
    Principal,
    Viewer,
    audit,
    issue_scoped_token,
    principal_from_token,
    require_session,
)
from .features import online_rows

router = APIRouter(prefix="/ml", tags=["ml"])

SessionViewer = Annotated[Principal, Depends(require_session("viewer"))]
SessionEngineer = Annotated[Principal, Depends(require_session("engineer"))]
DB = Annotated[Session, Depends(get_db)]

RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ALIAS_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


def _name(name: str) -> str:
    if not NAME_RE.fullmatch(name):
        raise HTTPException(422, "Invalid model name")
    return name


def _public_url() -> str | None:
    s = get_settings()
    return s.mlflow_public_url.rstrip("/") if s.mlflow_public_url else None


def training_compute() -> dict[str, Any]:
    """What training can use in this process (ADR-0040): PyTorch version, CUDA and the visible GPUs."""
    try:
        from openlakehouse_ml.torch_mlp import devices
    except ImportError:
        return {"torch": None, "cuda_available": False, "cuda_version": None, "devices": []}
    return devices()


@router.get("/status")
def status(p: Viewer) -> dict[str, Any]:
    s = get_settings()
    return {
        **mlflow_health(),
        "ui_path": f"{COOKIE_PATH}/",
        "public_url": _public_url(),
        "public_port": s.mlflow_public_port,
        "can_promote": p.has_role("engineer"),
        "compute": training_compute(),
    }


@router.get("/experiments")
def experiments(p: Viewer) -> list[dict[str, Any]]:
    rest = MlflowRest()
    out = []
    for e in rest.experiments():
        if e.get("lifecycle_stage") != "active":
            continue
        out.append(
            {
                "experiment_id": e["experiment_id"],
                "name": e["name"],
                "artifact_location": e.get("artifact_location"),
                "created_at": e.get("creation_time"),
                "updated_at": e.get("last_update_time"),
                "tags": {t["key"]: t["value"] for t in e.get("tags", []) or [] if not t["key"].startswith("mlflow.")},
            }
        )
    return sorted(out, key=lambda e: e["name"])


@router.get("/experiments/{experiment_id}/runs")
def experiment_runs(experiment_id: str, p: Viewer, limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
    if not experiment_id.isdigit():
        raise HTTPException(422, "Invalid experiment id")
    return [run_summary(r) for r in MlflowRest().search_runs([experiment_id], max_results=limit)]


@router.get("/runs/compare")
def compare_runs(
    p: Viewer, ids: str = Query(..., description="Comma-separated MLflow run ids (2-10)")
) -> dict[str, Any]:
    run_ids = [i.strip() for i in ids.split(",") if i.strip()]
    if not 1 <= len(run_ids) <= 10 or not all(RUN_ID_RE.fullmatch(i) for i in run_ids):
        raise HTTPException(422, "Give 1-10 MLflow run ids")
    rest = MlflowRest()
    runs = [run_summary(rest.run(i), all_metrics=True) for i in run_ids]
    metric_keys = sorted({k for r in runs for k in r["metrics"]})
    param_keys = sorted({k for r in runs for k in r["params"]})
    return {
        "runs": runs,
        "metrics": metric_keys,
        "params": param_keys,
        # Params whose value differs between the runs (what the comparison is about).
        "differing_params": [k for k in param_keys if len({str(r["params"].get(k)) for r in runs}) > 1],
    }


@router.get("/runs/{run_id}")
def get_run(run_id: str, p: Viewer) -> dict[str, Any]:
    if not RUN_ID_RE.fullmatch(run_id):
        raise HTTPException(422, "Invalid run id")
    return run_summary(MlflowRest().run(run_id), all_metrics=True)


@router.get("/models")
def models(p: Viewer) -> list[dict[str, Any]]:
    rest = MlflowRest()
    return [model_summary(rest, m["name"]) for m in sorted(rest.registered_models(), key=lambda m: m["name"])]


@router.get("/models/{name}")
def model(name: str, p: Viewer) -> dict[str, Any]:
    return model_summary(MlflowRest(), _name(name))


class PromoteIn(BaseModel):
    version: int = Field(ge=1)
    alias: str = Field("champion", min_length=1, max_length=64)
    reason: str | None = Field(None, max_length=500)


@router.post("/models/{name}/promote")
def promote(name: str, body: PromoteIn, p: SessionEngineer, request: Request) -> dict[str, Any]:
    """Point ``alias`` (default ``champion``) at a version. Engineers and admins only, from a workspace session
    (not from notebook code); every promotion is audited with the previous holder of the alias."""
    _name(name)
    if not ALIAS_RE.fullmatch(body.alias):
        raise HTTPException(422, "Invalid alias")
    rest = MlflowRest()
    rm = rest.registered_model(name)
    previous = next((a["version"] for a in rm.get("aliases", []) or [] if a["alias"] == body.alias), None)
    mv = rest.version(name, str(body.version))
    if mv.get("status") != "READY":
        raise HTTPException(409, f"Version {body.version} is not ready ({mv.get('status')})")
    rest.set_alias(name, body.alias, str(body.version))
    rest.set_version_tag(name, str(body.version), f"olh.promoted_to_{body.alias}_by", p.username)
    detail = f"{body.alias}: v{previous or '-'} -> v{body.version}" + (
        f"; reason: {body.reason}" if body.reason else ""
    )
    audit("ml.promote", "allowed", p.username, f"model {name}", detail)
    return {"name": name, "alias": body.alias, "version": body.version, "previous_version": previous}


# --- Online serving (ADR-0036) --------------------------------------------------------------------------------


class LookupIn(BaseModel):
    entities: list[str] = Field(min_length=1, max_length=500)
    as_of: dt.date | None = None
    online: bool = False  # from the online store, for a model that learned from feature views (ADR-0258)


class PredictIn(BaseModel):
    version: int | None = Field(None, ge=1)
    alias: str | None = Field(None, min_length=1, max_length=64)
    instances: list[dict[str, Any]] | None = Field(None, min_length=1, max_length=1000)
    lookup: LookupIn | None = None


@router.post("/models/{name}/predict")
async def predict(name: str, body: PredictIn, p: Analyst) -> dict[str, Any]:
    """Predictions from a registered model (``alias``, default ``champion``, or an exact ``version``) for feature
    ``instances``, or for ``lookup`` entities whose newest features at or before ``as_of`` are read from the
    model's feature table with the caller's own catalog access. Same artefact and inputs as batch_inference.
    With ``lookup.online`` they come from the online store (ADR-0258), if the model learned from feature views."""
    _name(name)
    if body.alias is not None and not ALIAS_RE.fullmatch(body.alias):
        raise HTTPException(422, "Invalid alias")
    if body.version is not None and body.alias is not None:
        raise HTTPException(422, "Give either version or alias")
    if body.lookup and body.lookup.online and body.lookup.as_of:
        raise HTTPException(422, "The online store has only the newest values; leave out as_of")
    if not get_settings().mlflow_tracking_uri:
        raise HTTPException(503, "MLflow is not configured in this deployment")
    try:
        from openlakehouse_ml.serving import ServingError, model_server
    except ImportError:  # pragma: no cover — the API image always ships the ML package
        raise HTTPException(503, "Model serving is not installed") from None

    def reader(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        res = query_service().execute(sql, "read", 1000, params=params, principal=p)
        names = [c["name"] for c in res.columns]
        return [dict(zip(names, r, strict=True)) for r in res.rows]

    def stored(views: list[str], entities: list[str]) -> list[dict[str, Any]]:
        with session_scope() as db:
            return online_rows(p, db, views, entities)

    try:
        out = await run_in_threadpool(
            lambda: model_server().predict(
                name,
                version=body.version,
                alias=body.alias,
                instances=body.instances,
                entities=body.lookup.entities if body.lookup else None,
                as_of=body.lookup.as_of.isoformat() if body.lookup and body.lookup.as_of else None,
                reader=reader,
                online=stored if body.lookup and body.lookup.online else None,
            )
        )
    except ServingError as e:
        audit("ml.predict", "denied" if e.status < 500 else "failed", p.username, f"model {name}", str(e)[:400])
        raise HTTPException(e.status, str(e)) from None
    except SqlRejected as e:
        raise HTTPException(422, f"Feature lookup failed: {e}") from None
    audit(
        "ml.predict",
        "allowed",
        p.username,
        f"model {name}",
        f"v{out['version']} {len(out['predictions'])} prediction(s) from {'lookup' if body.lookup else 'instances'}",
    )
    return out


def _to_ask(name: str, version: int | None) -> ask_model.Trained:
    try:
        return ask_model.one(_name(name), version)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(503, str(e)) from None


@router.get("/models/{name}/inputs")
def model_inputs(name: str, p: Analyst, version: int | None = Query(None, ge=1)) -> dict[str, Any]:
    """What a model reads (ADR-0180), with the common values of each input, from its table as the caller sees it."""
    t = _to_ask(name, version)
    try:
        return {**ask_model.overview(t), "yes_no": t.yes_no, "inputs": ask_model.inputs(t, ask_model.reader(p))}
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


class AskIn(BaseModel):
    case: dict[str, str | float | bool | None] = Field(min_length=1, max_length=500)
    version: int | None = Field(None, ge=1)


@router.post("/models/{name}/ask")
def ask(name: str, body: AskIn, p: Analyst) -> dict[str, Any]:
    """The answer of a model for one case, of which only some inputs need to be known (ADR-0180): the average over
    real rows for the rest, and how much each given input moved it."""
    t = _to_ask(name, body.version)
    try:
        out = ask_model.ask(t, dict(body.case), ask_model.reader(p), ask_model.predictor(t))
    except ValueError as e:
        audit("ml.ask", "denied", p.username, f"model {name}", str(e)[:400])
        raise HTTPException(422, str(e)) from None
    audit("ml.ask", "allowed", p.username, f"model {name}", f"v{t.version} from {len(out['effects'])} input(s)")
    return out


# --- MLflow UI on the ML origin --------------------------------------------------------------------------------


@router.post("/ui-session")
def ui_session(p: SessionViewer, response: Response) -> dict[str, Any]:
    """Set the ``olh_ml`` cookie (HttpOnly, SameSite=Strict, path ``/mlflow``) for the ML origin and return where
    the MLflow UI is. The token is usable only by nginx' auth check of that origin, never as an API token."""
    s = get_settings()
    token = issue_scoped_token(p, s.mlflow_token_ttl_s, ML_TOKEN_TYPE, "ui")
    response.set_cookie(
        COOKIE,
        token,
        max_age=s.mlflow_token_ttl_s,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=s.notebook_cookie_secure,
    )
    audit("ml.ui_session", "allowed", p.username, "mlflow ui")
    base = _public_url()
    path = f"{COOKIE_PATH}/"
    return {
        "path": path,
        "url": f"{base}{path}" if base else None,
        "port": s.mlflow_public_port,
        "expires_in": s.mlflow_token_ttl_s,
        "can_write": p.has_role("engineer"),
    }


@router.delete("/ui-session", status_code=204)
def end_ui_session() -> Response:
    r = Response(status_code=204)
    r.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, samesite="strict")
    return r


@router.get("/mlflow-auth", include_in_schema=False)
def mlflow_auth(request: Request, db: DB) -> Response:
    """nginx ``auth_request`` for every request to ``/mlflow/`` on the ML origin: the ``olh_ml`` cookie must
    hold a valid MLflow UI token of an active user; reads need viewer, writes engineer (see
    :func:`openlakehouse.ml.mlflow_access`)."""
    uri = request.headers.get("X-Original-URI", "")[:500]
    method = request.headers.get("X-Original-Method", "GET")[:10]
    token = request.cookies.get(COOKIE)
    p = principal_from_token(token, db) if token else None
    if p is None or p.scope != "mlflow":
        if token:
            audit("ml.ui", "denied", None, f"{method} {uri}"[:500], "invalid or expired MLflow UI session")
        return Response(status_code=401)
    need = mlflow_access(method, uri)
    if need == "deny":
        audit("ml.ui", "denied", p.username, f"{method} {uri}"[:500], "endpoint not available through the platform")
        return Response(status_code=403)
    if need == "write" and not p.has_role("engineer"):
        audit("ml.ui", "denied", p.username, f"{method} {uri}"[:500], f"write requires engineer, has {p.role}")
        return Response(status_code=403)
    return Response(status_code=204, headers={"X-OLH-User": p.username, "X-OLH-Role": p.role})
