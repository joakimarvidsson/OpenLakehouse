"""The README and the list of all real data, written from the pipelines themselves (ADR-0254)."""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("data_catalog", ROOT / "scripts/data_catalog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_list_is_up_to_date():
    # In its own process, because other tests change what the pipelines are
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, ROOT / "scripts/data_catalog.py", "--check"], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr[-500:]


def test_every_dataset_has_a_source_and_a_question():
    rows = [line for line in (ROOT / "docs/data.md").read_text().splitlines() if line.endswith("_medallion` |")]
    assert len(rows) > 50
    for row in rows:
        about, source, tables, _, question, name = (c.strip() for c in row.strip("|").split(" | "))
        assert about and re.match(r"\[[\w.-]+\]\(https://", source) and int(tables) > 0, row
        assert question != "–" and name.startswith("`"), row


def test_a_domain_without_a_heading_is_refused(script, monkeypatch):
    monkeypatch.setitem(script.HEADINGS, "Companies and markets", ())
    with pytest.raises(SystemExit, match="filings"):
        script.catalog()


@pytest.mark.parametrize("name", ["README.md", "docs/data.md", "docs/capability-matrix.md"])
def test_its_links_and_pictures_exist(name):
    page = ROOT / name
    for link in re.findall(r"\]\((?!https?:)([^)#]+)", page.read_text()):
        assert (page.parent / link).exists(), link


def test_the_readme_counts_as_many_pipelines_as_the_list():
    count = re.search(r"\n(\d+) pipelines load", (ROOT / "docs/data.md").read_text())[1]
    assert f"{count} pipelines load public data" in (ROOT / "README.md").read_text()
