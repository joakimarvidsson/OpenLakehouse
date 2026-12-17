"""`./olh assistant enable|disable` (ADR-0030) and the bundled Ollama service, checked without a running stack: the
script runs against a stub `docker` that records its calls, and the compose model is read with
`docker compose config`."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from test_gpu_compose import COMPOSE, _config, needs_docker

ROOT = Path(__file__).resolve().parents[3]
BASH = shutil.which("bash") or "/bin/bash"

STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$OLH_TEST_DOCKER_LOG"
case "$*" in *"cat tls-init /tls/ca.crt"*) echo "-----BEGIN CERTIFICATE-----" ;; esac
exit 0
"""


@pytest.fixture
def olh(tmp_path):
    """Run a copy of ./olh in ``tmp_path`` (its .env, .tls and logs stay there) with the stub docker."""
    shutil.copy(ROOT / "olh", tmp_path / "olh")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(STUB)
    (bindir / "docker").chmod(stat.S_IRWXU)
    log = tmp_path / "docker.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("OLH_")}
    env.update(PATH=f"{bindir}:{env['PATH']}", OLH_TEST_DOCKER_LOG=str(log), OLH_PROJECT="olhtest")

    def run(*args: str) -> subprocess.CompletedProcess:
        log.write_text("")
        return subprocess.run(  # noqa: S603 — fixed argv
            [BASH, str(tmp_path / "olh"), *args], capture_output=True, text=True, env=env, cwd=tmp_path
        )

    run.env_file = tmp_path / ".env"
    run.calls = lambda: [c for c in log.read_text().splitlines() if c]
    return run


def _env(path: Path) -> dict[str, str]:
    return dict(
        line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#")
    )


def test_enable_configures_the_api_starts_ollama_and_pulls_the_model(olh):
    r = olh("assistant", "enable", "qwen2.5-coder:1.5b")
    assert r.returncode == 0, r.stderr
    env = _env(olh.env_file)
    assert env["OLH_ASSISTANT_ENABLED"] == "1"
    assert env["OLH_ASSISTANT_URL"] == "http://ollama:11434/v1"
    assert env["OLH_ASSISTANT_MODEL"] == "qwen2.5-coder:1.5b"
    calls = olh.calls()
    up = next(c for c in calls if " up -d " in c)
    assert "--profile assistant" in up and "-p olhtest" in up
    assert any(c.endswith("exec -T ollama ollama pull qwen2.5-coder:1.5b") for c in calls)
    assert oct(olh.env_file.stat().st_mode & 0o777) == "0o600"  # secrets file stays private


def test_enable_defaults_to_the_7b_model_and_keeps_a_chosen_one(olh):
    assert olh("assistant", "enable").returncode == 0
    assert _env(olh.env_file)["OLH_ASSISTANT_MODEL"] == "qwen2.5-coder:7b"
    assert olh("assistant", "enable", "llama3.2:3b").returncode == 0
    assert olh("assistant", "pull").returncode == 0
    assert olh.calls()[-1].endswith("exec -T ollama ollama pull llama3.2:3b")


def test_enable_refuses_model_names_that_are_not_plain(olh):
    for bad in ("x;rm -rf /", "a b", "$(id)"):
        r = olh("assistant", "enable", bad)
        assert r.returncode == 2 and "invalid model name" in r.stderr, bad
        assert not any(" up " in c for c in olh.calls())
    assert "OLH_ASSISTANT_ENABLED" not in _env(olh.env_file)


def test_disable_turns_it_off_and_stops_ollama(olh):
    assert olh("assistant", "enable", "qwen2.5-coder:1.5b").returncode == 0
    r = olh("assistant", "disable")
    assert r.returncode == 0, r.stderr
    env = _env(olh.env_file)
    assert env["OLH_ASSISTANT_ENABLED"] == "0" and "OLH_ASSISTANT_URL" not in env
    calls = olh.calls()
    assert any(c.endswith("stop ollama") for c in calls)
    up = next(c for c in calls if " up -d " in c)
    assert "--profile assistant" not in up


def test_unknown_subcommand_prints_usage(olh):
    r = olh("assistant", "start")
    assert r.returncode == 2 and "usage: ./olh assistant" in r.stderr


@needs_docker
def test_ollama_service_is_opt_in_unprivileged_and_not_published(tmp_path):
    assert "ollama" not in _config(tmp_path, COMPOSE)["services"]
    svc = _config(tmp_path, COMPOSE, profiles=("lite", "assistant"))["services"]["ollama"]
    assert svc["user"] == "65534:65534" and svc["read_only"] is True
    assert not svc.get("ports")
    assert svc["networks"] == {"lakehouse": None} or list(svc["networks"]) == ["lakehouse"]
