"""Numerai submission gate (ADR-0023). Submissions are DISABLED by default and this release has no upload path.

``numerai_submit`` exists so that the refusal is visible, audited and tested like any other run: an engineer's
attempt creates a failed run with the reason, and the existing ``pipeline.run`` audit entry records who tried.
The step refuses on every path:

* ``OLH_NUMERAI_SUBMISSIONS_ENABLED`` off (the default): refused with "disabled";
* flag on: still refused, because no Numerai upload client exists in this build. Adding one is a separate,
  reviewed change that needs its own ADR, credentials handling and tests.

Nothing in this module makes a network call.
"""

from __future__ import annotations

from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import Param, Pipeline, Step, StepContext, StepOutcome

from .pipeline import NAME_RE


class SubmissionRefused(RuntimeError):
    """A submission attempt was refused. Nothing was sent."""


def submit(ctx: StepContext) -> StepOutcome:
    if not get_settings().numerai_submissions_enabled:
        reason = "Numerai submissions are disabled (OLH_NUMERAI_SUBMISSIONS_ENABLED is off); nothing was sent"
    else:
        reason = "no Numerai upload client is included in this release; nothing was sent"
    ctx.log(f"Submission of {ctx.params['model_name']} refused: {reason}", "WARN")
    raise SubmissionRefused(reason)


def validate_submit(p: dict) -> None:
    if not NAME_RE.fullmatch(p.get("model_name") or ""):
        raise ValueError("model_name must match ^[a-z][a-z0-9_]{0,47}$")


pipeline = Pipeline(
    name="numerai_submit",
    title="Numerai Classic: submit predictions (refused)",
    description="Attempts a Numerai tournament submission. Refused: submissions are disabled by default "
    "(OLH_NUMERAI_SUBMISSIONS_ENABLED) and this release contains no upload client (ADR-0023).",
    domain="numerai",
    params=[Param("model_name", "string", "numerai_ret", "Registered model whose predictions would be submitted")],
    validate=validate_submit,
    steps=[
        Step(
            "submit",
            "Refuse the submission (disabled by default; no upload client in this release)",
            submit,
            inputs=["gld_ml.predictions_<model>"],
            outputs=[],
        )
    ],
)
