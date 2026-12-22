"""Agent evaluations on hosted runners (ADR-0075): scripts/model_eval.py and .github/workflows/model-eval.yml."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/model-eval.yml"


def _script(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OLH_")}
    env |= {"OLH_ASSISTANT_URL": "http://127.0.0.1:9/v1", "OLH_ASSISTANT_MODEL": "tiny:1b"}  # nothing listens there
    cmd = [sys.executable, str(ROOT / "scripts/model_eval.py"), *args]
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)  # noqa: S603


def test_the_script_needs_no_platform_and_a_run_without_a_model_fails(tmp_path):
    cases = ["--case", "order_count", "--case", "explain_failure"]
    for part in ("1", "2"):
        done = _script("run", *cases, "--shard", f"{part}/2", "--json", f"part-{part}.json", cwd=tmp_path)
        assert done.returncode == 0 and "model unavailable" in done.stdout, done.stderr
    done = _script("report", "--json", "all.json", "part-1.json", "part-2.json", cwd=tmp_path)
    assert done.returncode == 1 and "(0 of 2) with no model" in done.stdout, done.stderr
    assert [r["id"] for r in json.loads((tmp_path / "all.json").read_text())["results"]] == [
        "order_count",
        "explain_failure",
    ]


def test_the_workflow_runs_the_pinned_model_server_with_read_access_only():
    text = WORKFLOW.read_text()
    wf = yaml.safe_load(text)
    assert wf["permissions"] == {"contents": "read"} and "secrets." not in text
    compose = (ROOT / "infra/compose/docker-compose.yml").read_text()
    assert re.findall(r"ollama/ollama:\S+", text)[0] in compose
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), "inputs reach the shell as environment variables"
            assert "uses" not in step or re.search(r"@[0-9a-f]{40}$", step["uses"])
