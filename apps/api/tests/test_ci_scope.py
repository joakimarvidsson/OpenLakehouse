"""CI spends Actions minutes only where a change needs them (ADR-0042)."""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("ci_scope", ROOT / "scripts/ci_scope.py")
ci_scope = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_scope)


def test_documentation_only_changes_skip_the_heavy_jobs():
    assert ci_scope.scope(["docs/runbook.md", "PROGRESS.md", "apps/web/README.md"]) == {
        "acceptance": False,
        "arm64": False,
    }


def test_code_changes_run_acceptance_but_not_arm64():
    assert ci_scope.scope(["apps/api/src/openlakehouse/tracing.py", "docs/x.md"]) == {
        "acceptance": True,
        "arm64": False,
    }
    assert ci_scope.scope(["apps/web/src/pages/Models.tsx"])["arm64"] is False


def test_image_inputs_run_both():
    for path in (
        "apps/api/Dockerfile",
        "uv.lock",
        "apps/web/package-lock.json",
        "packages/ml/pyproject.toml",
        "infra/compose/docker-compose.yml",
        ".github/workflows/ci.yml",
    ):
        assert ci_scope.scope([path]) == {"acceptance": True, "arm64": True}, path


def test_cli_prints_github_outputs(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("uv.lock\n"))
    assert ci_scope.main() == 0
    assert capsys.readouterr().out.split() == ["acceptance=true", "arm64=true"]


def test_workflow_gates_the_heavy_jobs():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    on = wf[True] if True in wf else wf["on"]  # PyYAML reads the `on` key as True
    assert "ready_for_review" in on["pull_request"]["types"]
    jobs = wf["jobs"]
    decide = " ".join(s.get("run", "") for s in jobs["changes"]["steps"])
    assert "ci_scope.py" in decide and 'DRAFT" = "true"' in decide
    for name in ("acceptance", "arm64-images"):
        assert "changes" in jobs[name]["needs"] and "needs.changes.outputs" in jobs[name]["if"], name
    # The fast jobs always run.
    assert "if" not in jobs["python"] and "if" not in jobs["web"]
