"""The recovery runbook (docs/runbook.md) only names commands, scripts, settings, pipelines and links that exist."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RUNBOOK = (ROOT / "docs/runbook.md").read_text()


def test_olh_commands_exist():
    olh = (ROOT / "olh").read_text()
    commands = set(re.findall(r"^  ([a-z|-]+)\)", olh, re.M))
    known = {c for group in commands for c in group.split("|")}
    used = set(re.findall(r"\./olh ([a-z-]+)", RUNBOOK))
    assert used and used <= known, used - known


def test_api_cli_commands_exist():
    cli = (ROOT / "apps/api/src/openlakehouse/cli.py").read_text()
    known = set(re.findall(r'add_parser\("([a-z-]+)"', cli))
    used = set(re.findall(r"openlakehouse-api ([a-z-]+)", RUNBOOK))
    assert used and used <= known, used - known


def test_scripts_and_compose_services_exist():
    for script in set(re.findall(r"scripts/[\w.-]+", RUNBOOK)):
        assert (ROOT / script).is_file(), script
    compose = (ROOT / "infra/compose/docker-compose.yml").read_text()
    services = set(re.findall(r"^  ([a-z][a-z0-9-]*):\n", compose, re.M))
    for names in re.findall(
        r"\./olh (?:logs|compose restart|compose exec|compose run --rm --no-deps) ([a-z -]+)", RUNBOOK
    ):
        for name in names.split():
            if name in ("openlakehouse-api", "python", "psql", "and"):  # a program in the container
                break
            assert name in services, name


def test_settings_pipelines_and_endpoints_exist(control_db):
    from openlakehouse.config import Settings

    fields = {f"OLH_{k.upper()}" for k in Settings.model_fields}
    elsewhere = (ROOT / "olh").read_text() + (ROOT / "infra/compose/docker-compose.yml").read_text()
    for var in set(re.findall(r"OLH_[A-Z0-9_]+", RUNBOOK)):
        assert var in fields or var in elsewhere, var
    from fastapi.testclient import TestClient
    from openlakehouse.main import create_app

    client = TestClient(create_app(run_startup=False))
    for method, path in set(re.findall(r"(GET|POST) (/api/[a-z/_-]+)", RUNBOOK)):
        # Unauthenticated: 401/403 or a body, but never "no such route".
        assert client.request(method, path).status_code not in (404, 405), path
    from importlib.metadata import entry_points

    pipelines = {e.name for e in entry_points(group="openlakehouse.pipelines")} | {"platform_backup"}
    for name in set(re.findall(r"`([a-z_]+)` pipeline", RUNBOOK)):
        assert name in pipelines, name


def test_links_resolve():
    for target in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", RUNBOOK):
        if not target.startswith("http"):
            assert (ROOT / "docs" / target).exists(), target
    ops = (ROOT / "docs/operations.md").read_text().lower()
    assert "## backup and restore (adr-0024)" in ops
