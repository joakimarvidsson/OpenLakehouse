"""Which sources a change is tried on (ADR-0197)."""

import importlib.util
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("live_domains", ROOT / "scripts/live_domains.py")
live_domains = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(live_domains)
KNOWN = ["air", "colleges", "weather"]


def diff(path: str, *lines: str) -> list[str]:
    return [f"diff --git a/{path} b/{path}\n", f"--- a/{path}\n", f"+++ b/{path}\n", *[f"{x}\n" for x in lines]]


def test_a_new_version_number_asks_no_source():
    change = ["@@ -3 +3 @@", '-version = "1.0.0"', '+version = "1.1.0"']
    both = [*diff("domains/air/pyproject.toml", *change), *diff("domains/weather/pyproject.toml", *change)]
    assert live_domains.changed_domains(both, KNOWN) == []


def test_changed_code_and_dependencies_ask_their_source():
    code = diff("domains/air/src/openlakehouse_air/source.py", "@@ -1 +1 @@", "-a = 1", "+a = 2")
    needs = diff("domains/weather/pyproject.toml", "@@ -9 +9 @@", '-  "httpx==0.28.0",', '+  "httpx==0.29.0",')
    other = diff("apps/api/src/openlakehouse/main.py", "@@ -1 +1 @@", "+x = 1")
    places = diff("domains/places/src/x.py", "@@ -1 +1 @@", "+x = 1")  # has no source of its own
    assert live_domains.changed_domains([*code, *needs, *other, *places], KNOWN) == ["air", "weather"]


def test_a_changed_workflow_asks_every_source():
    assert live_domains.changed_domains(diff(live_domains.WORKFLOW, "+x: 1"), KNOWN) == KNOWN


def test_every_week_all_sources_are_asked():
    """A domain with a live test cannot be forgotten."""
    text = (ROOT / live_domains.WORKFLOW).read_text()
    flow = yaml.safe_load(text)
    decide = flow["jobs"]["changes"]["steps"][-1]["run"]
    assert "--all" in decide and "cron" in str(flow[True]["schedule"])
    assert flow["jobs"]["sources"]["strategy"]["matrix"]["domain"] == "${{ fromJSON(needs.changes.outputs.domains) }}"
    every = live_domains.every_domain()
    assert len(every) > 30 and {"weather", "filings", "colleges"} <= set(every)
    assert json.loads(json.dumps(every)) == every
