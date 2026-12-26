"""Notebooks that the assistant drafts (ADR-0091): text, a query and a chart per step.

The model does not write Python. It gives what a dashboard widget has, checked the same way, and the code around it is
written here, so that a drafted notebook holds nothing that a person would have to vet line by line.
"""

from __future__ import annotations

import re
from typing import Any

from . import drafts
from .security import Principal

MAX_STEPS = 8
ROWS = 10_000  # per query, as in the templates
STEPS_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_STEPS,
    "items": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "maxLength": 2000, "description": "What this step looks at, in Markdown"},
            **drafts.WIDGETS_SCHEMA["items"]["properties"],
        },
        "required": ["title", "text", "sql", "chart"],
    },
}
TIME = re.compile(r"^(DATE|TIMESTAMP)", re.I)


def _names(project: str) -> set[str]:
    """The notebooks of a project, by their names."""
    from fastapi import HTTPException

    from .db import session_scope
    from .notebooks import AgentClient, project_dir, resolve_project

    try:
        with session_scope() as db:
            folder = project_dir(resolve_project(db, project))
        return {f["name"] for f in AgentClient().request("GET", f"/files/{folder}")}
    except HTTPException as e:
        raise ValueError(str(e.detail)) from None


def check(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A new notebook. Every query is run for one row as the caller, and all problems are reported together."""
    project = str(args.get("project") or "").strip()
    projects = drafts._tool(p, "list_models", {})["projects"]
    if project not in projects:
        raise ValueError(f"unknown project {project!r}; projects are {projects}")
    title = drafts._line(args.get("title"), 128)
    name = re.sub(r"[^A-Za-z0-9_]+", "-", title).strip("-_").lower()[:64]
    if not name:
        raise ValueError("title is required")
    if name in _names(project):
        raise ValueError(f"notebook {name!r} already exists in project {project!r}; choose another title")
    given = args.get("steps")
    if not isinstance(given, list) or not 1 <= len(given) <= MAX_STEPS:
        raise ValueError(f"steps is a list of 1 to {MAX_STEPS} steps")
    steps, errors = [], []
    for i, s in enumerate(given, 1):
        try:
            types: dict[str, str] = {}
            step = drafts._widget(p, s, types=types)
            steps.append({**step, "text": str(s.get("text") or "").strip()[:2000], "types": types})
        except ValueError as e:
            errors.append(f"step {i}: {e}")
    if errors:
        raise ValueError("the draft was not accepted. " + "; ".join(errors))
    return {
        "project": project,
        "name": name,
        "title": title,
        "steps": [{k: v for k, v in s.items() if k != "types"} for s in steps],
        "source": source(title, steps),
    }


def _literal(text: str) -> str:
    """A Python string: over several lines when nothing in it needs escaping, so that queries stay easy to edit."""
    if "\\" in text or '"""' in text or not text.isprintable() and not text.replace("\n", "").isprintable():
        return repr(text)
    body = "\n".join(f"        {line}".rstrip() for line in text.split("\n"))
    return f'"""\n{body}\n        """'


def _markdown(text: str) -> str:
    """Text that a model wrote, without HTML and without images, which would load an address of its choice."""
    return text.replace("<", "&lt;").replace("![", "[")


def _field(column: str, types: dict[str, str], kind: str = "") -> str:
    """An Altair field with its type. The characters with a meaning in field names are escaped."""
    of = types.get(column, "")
    kind = kind or ("T" if TIME.match(of) else "Q" if drafts.NUMERIC.search(of) else "N")
    return re.sub(r"([.\[\]:\\])", r"\\\1", column) + f":{kind}"


def _shown(step: dict[str, Any], data: str) -> str:
    """The expression that shows the result of a step."""
    chart, title, label = step["chart"], step["title"], _markdown(step["title"])
    kind, ys = chart["type"], chart["y"]
    if kind == "table":
        return f"mo.ui.table({data}, label={label!r})"
    if kind == "kpi":
        return f"mo.stat({data}[{ys[0]!r}].iloc[0] if len({data}) else None, label={label!r}, bordered=True)"
    x = chart["x"]
    number = drafts.NUMERIC.search(step["types"].get(x, ""))
    mark = {"scatter": "point", "map": "bar"}.get(kind, kind)  # maps are for dashboards
    across = _field(x, step["types"], "O" if mark == "bar" and number else "")
    if len(ys) == 1:
        encode = f"x=alt.X({across!r}, title={x!r}), y=alt.Y({_field(ys[0], step['types'], 'Q')!r}, title={ys[0]!r})"
        base = f"alt.Chart({data}, title={title!r})"
    else:
        encode = f'x=alt.X({across!r}, title={x!r}), y=alt.Y("value:Q", title=None), color="series:N"'
        base = f'alt.Chart({data}, title={title!r}).transform_fold({ys!r}, as_=["series", "value"])'
    return f"mo.ui.altair_chart(\n        {base}\n        .mark_{mark}()\n        .encode({encode})\n    )"


def source(title: str, steps: list[dict[str, Any]]) -> str:
    """The marimo notebook. It reads data as the person who runs it, through the SDK (ADR-0019)."""
    charts = any(s["chart"]["type"] not in ("kpi", "table") for s in steps)
    first = ["    import altair as alt"] if charts else []
    names = "alt, connect, mo" if charts else "connect, mo"
    cells = [
        "\n".join(
            [
                "def _():",
                *first,
                "    import marimo as mo",
                "    from openlakehouse_sdk.notebook import connect",
                "",
                f"    return {names}",
            ]
        ),
        "def _(connect):\n    olh = connect()\n    return (olh,)",
        f"def _(mo):\n    mo.md({_literal(_markdown('# ' + title))})\n    return",
    ]
    for i, s in enumerate(steps, 1):
        data = f"step_{i}"
        text = f"## {s['title']}" + (f"\n\n{s['text']}" if s["text"] else "")
        cells.append(f"def _(mo):\n    mo.md({_literal(_markdown(text))})\n    return")
        cells.append(
            f"def _(olh):\n    {data} = olh.sql(\n        {_literal(s['sql'])},\n        limit={ROWS},\n"
            f"    ).to_pandas()\n    return ({data},)"
        )
        uses = f"alt, mo, {data}" if s["chart"]["type"] not in ("kpi", "table") else f"mo, {data}"
        cells.append(f"def _({uses}):\n    {_shown(s, data)}\n    return")
    body = "\n\n\n".join(f"@app.cell\n{c}" for c in cells)
    return (
        f'import marimo\n\n__generated_with = "0.25.1"\napp = marimo.App(width="medium")\n\n\n{body}\n\n\n'
        'if __name__ == "__main__":\n    app.run()\n'
    )
