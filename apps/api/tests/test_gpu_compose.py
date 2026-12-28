"""GPU deployment (ADR-0040): the override reserves NVIDIA GPUs for exactly the services that train, and the api
image build takes the CUDA wheel index as a build argument (empty = the locked CPU build)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "infra/compose/docker-compose.yml"
GPU = ROOT / "infra/compose/docker-compose.gpu.yml"


def _config(tmp_path: Path, *files: Path, profiles: tuple[str, ...] = ("full",), **env: str) -> dict:
    envfile = tmp_path / "olh.env"
    values = {
        "OLH_ENV_FILE": str(envfile),
        "OLH_PROFILE": "full",
        "OLH_NOTEBOOK_SERVER_TOKEN": "x",
        "OLH_PG_PASSWORD": "x",
        "OLH_S3_ROOT_USER": "x",
        "OLH_S3_ROOT_PASSWORD": "x",
        **env,
    }
    # Every other required variable gets a placeholder: only the structure is checked here.
    for _ in range(5):
        envfile.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        args = ["docker", "compose", "-p", "gputest", "--env-file", str(envfile)]
        for f in files:
            args += ["-f", str(f)]
        for profile in profiles:
            args += ["--profile", profile]
        args += ["config", "--format", "json"]
        # The caller's OLH_* variables (e.g. OLH_ENV_FILE set by scripts/acceptance.sh) would override the env file.
        clean = {k: v for k, v in os.environ.items() if not k.startswith("OLH_")}
        r = subprocess.run(args, capture_output=True, text=True, env=clean)  # noqa: S603 — fixed argv
        if r.returncode == 0:
            return json.loads(r.stdout)
        missing = re.findall(r"required variable (\w+)", r.stderr)
        if not missing:
            raise AssertionError(r.stderr)
        values.update(dict.fromkeys(missing, "x"))
    raise AssertionError("compose config did not converge")


def _gpu_services(cfg: dict) -> dict[str, list]:
    out = {}
    for name, svc in cfg["services"].items():
        devices = ((svc.get("deploy") or {}).get("resources") or {}).get("reservations", {}).get("devices")
        if devices:
            out[name] = devices
    return out


needs_docker = pytest.mark.skipif(shutil.which("docker") is None, reason="docker compose is not installed")


@needs_docker
def test_gpu_override_reserves_gpus_for_training_services_only(tmp_path):
    assert _gpu_services(_config(tmp_path, COMPOSE)) == {}
    gpus = _gpu_services(_config(tmp_path, COMPOSE, GPU))
    assert set(gpus) == {"api", "dagster-daemon"}
    for devices in gpus.values():
        assert devices == [{"capabilities": ["gpu"], "driver": "nvidia", "count": -1}]  # -1 = all
    two = _gpu_services(_config(tmp_path, COMPOSE, GPU, OLH_GPU_COUNT="2"))
    assert two["api"][0]["count"] == 2


@needs_docker
def test_api_build_takes_the_torch_index(tmp_path):
    assert _config(tmp_path, COMPOSE)["services"]["api"]["build"]["args"]["OLH_TORCH_INDEX"] == ""
    idx = "https://download.pytorch.org/whl/cu132"
    assert _config(tmp_path, COMPOSE, OLH_TORCH_INDEX=idx)["services"]["api"]["build"]["args"]["OLH_TORCH_INDEX"] == idx


def test_dockerfile_reinstalls_the_locked_torch_version_from_the_index():
    text = (ROOT / "apps/api/Dockerfile").read_text()
    assert "ARG OLH_TORCH_INDEX=" in text
    # Same version as the lock (no drift between CPU and CUDA images), and the build fails if it is not CUDA.
    assert '--reinstall-package torch "torch==$v"' in text and "assert torch.version.cuda" in text


def test_a_new_domain_adds_no_layer_to_the_image():
    # Docker refuses more than 125 layers ("max depth exceeded"), which the 53rd domain reached
    text = (ROOT / "apps/api/Dockerfile").read_text()
    assert "\nCOPY domains domains\n" in text and "COPY domains/" not in text
    assert sum(line.startswith(("COPY", "RUN", "ADD")) for line in text.splitlines()) < 40
    for folder in (ROOT / "domains").iterdir():
        if (folder / "pyproject.toml").exists():  # the image installs openlakehouse-<folder>
            assert f'name = "openlakehouse-{folder.name}"' in (folder / "pyproject.toml").read_text()


def test_olh_gpu_command_uses_the_override():
    olh = (ROOT / "olh").read_text()
    assert "docker-compose.gpu.yml" in olh and "cmd_gpu" in olh and "OLH_TORCH_INDEX" in olh
    assert 'gpu) shift; cmd_gpu "$@" ;;' in olh
