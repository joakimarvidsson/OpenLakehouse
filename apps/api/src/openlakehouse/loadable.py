"""Data that nobody has loaded yet, but a pipeline could (ADR-0124).

Somebody asks for the price of copper, and no table has it. "There is no such data" is true and of little use: the
pipeline that loads it is installed and has never run. A pipeline names the topics it brings data on. When a question
has one of them and no Gold table of the pipeline exists, the pipeline is worth a hint.
"""

from __future__ import annotations

import re
from typing import Any

from .config import PROD
from .lakehouse.catalog import get_catalog
from .pipelines.base import Pipeline
from .pipelines.runner import runner


def words(text: str) -> list[str]:
    """Lower-case words without the ending of a plural, so that "bond yields" and "the yield of a bond" can meet."""

    def singular(w: str) -> str:
        if len(w) > 4 and w.endswith("ies"):
            return w[:-3] + "y"
        return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w

    return [singular(w) for w in re.findall(r"[a-z0-9]+", text.lower())]


def matches(question: str, topics: tuple[str, ...]) -> int:
    """How many of the topics the question names. A topic of several words has to be there as a whole."""
    asked = f" {' '.join(words(question))} "
    return sum(f" {' '.join(words(t))} " in asked for t in topics)


def gold_tables(pipeline: Pipeline) -> list[str]:
    return [t for s in pipeline.steps for t in s.outputs if t.startswith("gld_")]


def _exists(ident: str) -> bool:
    return get_catalog("read", PROD).table_exists(ident)


def fitting(question: str, limit: int = 2) -> list[dict[str, Any]]:
    """The pipelines that would bring what the question is about, best first. One whose tables are there is left out,
    also when the user may not read them: then the answer is not to load them again."""
    scored = [(matches(question, p.topics), p) for p in runner().pipelines.values() if p.topics]
    ranked = sorted((x for x in scored if x[0]), key=lambda x: -x[0])
    out: list[dict[str, Any]] = []
    for _, p in ranked:
        if len(out) == limit:
            break
        tables = gold_tables(p)
        if tables and not any(_exists(t) for t in tables):
            out.append({"pipeline": p.name, "description": p.description, "would_build": tables})
    return out
