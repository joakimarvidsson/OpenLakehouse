#!/usr/bin/env python3
"""Write docs/data.md: all real data that an installation can load, with its source, a question and a dashboard.

    uv run python scripts/data_catalog.py          write it
    uv run python scripts/data_catalog.py --check  exit 1 when it is not up to date

The pipelines say all of this themselves, so nobody has to keep a second list (ADR-0254)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

# The pipelines are only read, and the settings of an installation are not needed for it
for name in ("OLH_POLARIS_ROOT_ID", "OLH_POLARIS_ROOT_SECRET", "OLH_S3_ROOT_USER", "OLH_S3_ROOT_PASSWORD"):
    os.environ.setdefault(name, "not-needed")
os.environ.setdefault("OLH_JWT_SECRET", "not-needed-to-read-the-pipelines-0123456789")

from openlakehouse import dashboards  # noqa: E402
from openlakehouse.loadable import gold_tables  # noqa: E402
from openlakehouse.pipelines.base import Pipeline  # noqa: E402
from openlakehouse.pipelines.execution import discover_pipelines  # noqa: E402

TARGET = Path(__file__).parents[1] / "docs/data.md"
# Domain of the pipeline: the heading under which it stands
HEADINGS: dict[str, tuple[str, ...]] = {
    "Companies and markets": (
        "filings",
        "banks",
        "commodities",
        "crypto",
        "funding",
        "holdings",
        "loans",
        "markets",
        "numerai",
        "positions",
        "yields",
    ),
    "Economies": ("centralbanks", "countries", "economies", "electricity", "emissions", "europe", "agriculture"),
    "Governments and elections": ("debt", "contracts", "elections", "regulations"),
    "People and work": (
        "businesses",
        "colleges",
        "complaints",
        "counties",
        "homes",
        "households",
        "housing",
        "mortgages",
        "moves",
        "nonprofits",
        "occupations",
        "places",
        "population",
        "refugees",
        "wealth",
    ),
    "Health and food": ("foods", "health", "medicare", "medicines"),
    "Earth, weather and space": ("air", "climate", "hazards", "hurricanes", "planet", "space", "weather"),
    "Travel, technology and more": (
        "aimodels",
        "borders",
        "conflicts",
        "flights",
        "football",
        "roads",
        "vulnerabilities",
    ),
}
_SEC = "https://www.sec.gov/data-research"


def _source(value: str) -> str | None:
    """A link to where the data comes from. Data made from other tables of the lakehouse has none."""
    if value.startswith("sec:"):
        return f"[sec.gov]({_SEC})"
    if not value.startswith("https://"):
        return None
    return f"[{urlsplit(value).netloc.removeprefix('www.')}]({value})"


def _row(p: Pipeline, boards: dict[str, str]) -> str:
    links = list(dict.fromkeys(s for s in map(_source, p.steps[0].inputs) if s))
    about = p.title.split(":")[0]
    if p.terms:
        about += f" ([terms]({p.terms}) to agree to)"
    cells = (
        about,
        ", ".join(links) or "made from other tables here",
        str(len(gold_tables(p))),
        boards.get(p.name, "–"),
        p.example or "–",
        f"`{p.name}`",
    )
    return "| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |"


def catalog() -> str:
    pipelines = [p for p in discover_pipelines().values() if p.topics]
    boards = {t["pipeline"]: t["title"] for t in dashboards.TEMPLATES.values() if t.get("pipeline")}
    known = {domain for domains in HEADINGS.values() for domain in domains}
    if homeless := sorted({p.domain for p in pipelines} - known):
        raise SystemExit(f"Give these domains a heading in scripts/data_catalog.py: {', '.join(homeless)}")
    tables = sum(len(gold_tables(p)) for p in pipelines)
    lines = [
        "# Real data",
        "",
        "<!-- Written by scripts/data_catalog.py from the pipelines themselves. Do not edit it by hand. -->",
        "",
        f"{len(pipelines)} pipelines load real data from its original source into Bronze, Silver and Gold, with "
        f"{tables} Gold tables in all. Nothing is generated, and no source needs an account or a key. Load one on its "
        "page under **Pipelines**, or all that are missing with **Load all** on the home page. Each has a schedule "
        "that keeps it up to date, and most have a dashboard that is ready to use.",
        "",
        "What each source allows stands in [licensing.md](research/licensing.md), and each table names its source. "
        "Sizes, times and settings for mirrors stand in [operations.md](operations.md). Some data of the SEC needs a "
        "contact in `OLH_SEC_CONTACT`, because the SEC asks programs for one.",
        "",
    ]
    for heading, domains in HEADINGS.items():
        lines += [
            f"## {heading}",
            "",
            "| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |",
            "|---|---|---|---|---|---|",
            *(_row(p, boards) for p in sorted(pipelines, key=lambda p: p.title.lower()) if p.domain in domains),
            "",
        ]
    return "\n".join(lines).rstrip("\n") + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only say whether it is up to date")
    text = catalog()
    if parser.parse_args().check:
        if TARGET.read_text() != text:
            sys.exit("docs/data.md is not up to date: run `uv run python scripts/data_catalog.py`")
        return
    TARGET.write_text(text)


if __name__ == "__main__":
    main()
