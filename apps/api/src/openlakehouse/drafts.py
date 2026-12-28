"""Checks for changes that a model drafted: SQL models, dashboards, schedules, tests, docs (ADR-0058 to 0065).

Used by the workspace agent's proposals and by the MCP request tools. A check returns the draft to show the user, or
raises ``ValueError`` with what to fix. It reads the platform only through MCP tools, as the caller, so role checks
and audit apply, and it never returns row values.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

import sqlglot
from pydantic import ValidationError
from sqlglot import exp

from .security import Principal

MAX_WIDGETS = 6
WIDGETS_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_WIDGETS,
    "items": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 128},
            "sql": {"type": "string", "minLength": 1, "maxLength": 20000},
            "chart": {"type": "string", "enum": ["kpi", "bar", "line", "area", "scatter", "map", "table"]},
            "x": {
                "type": "string",
                "description": "Column on the x axis; for a map, the countries, the states of the USA, the county_code "
                "of its counties, or the names of points, whose query also has latitude and longitude",
            },
            "y": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Value columns; for a kpi, the one value column",
            },
        },
        "required": ["title", "sql", "chart"],
    },
}


def _line(v: Any, limit: int) -> str:
    return " ".join(str(v or "").split())[:limit]


def _tool(p: Principal, name: str, args: dict[str, Any]) -> dict[str, Any]:
    from .routers import mcp

    try:
        res = mcp.call_tool(p, {"name": name, "arguments": args})
    except LookupError as e:  # an argument the model left out or got wrong: tell it, do not fail the turn
        raise ValueError(str(e)) from None
    if res["isError"]:
        raise ValueError(res["content"][0]["text"])
    return res["structuredContent"]


def lost_groups(sql: str) -> list[str]:
    """The GROUP BY columns of a query that returns none of them (ADR-0083): its rows do not say what they are about."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return []
    group = tree.args.get("group") if isinstance(tree, exp.Select) else None
    keys = group.expressions if group else []
    if not keys or not all(isinstance(k, exp.Column) for k in keys):  # positions, ALL and expressions: not judged
        return []
    columns = [c for e in tree.expressions for c in e.find_all(exp.Column)]
    shown = {c.name.lower() for c in columns if not c.find_ancestor(exp.AggFunc)}
    names = {e.alias_or_name.lower() for e in tree.expressions}
    if tree.is_star or any(k.name.lower() in shown | names for k in keys):
        return []
    return [k.sql(dialect="duckdb") for k in keys]


def check_query(p: Principal, args: dict[str, Any], empty_ok: bool = False) -> dict[str, Any]:
    """A read-only query for the SQL editor. For people who may run SQL, the engine plans it as them, so that wrong
    table and column names go back to the model. It is then run for one row, and a query that finds nothing goes back
    once too: that is how a join on the wrong column shows. So does one that does not return what it groups by.
    ``empty_ok`` accepts both."""
    from .lakehouse.query import check_allowed

    sql = str(args.get("sql") or "").strip().rstrip(";").strip()
    if not sql:
        raise ValueError("sql is required")
    if len(sql) > 20000:
        raise ValueError("the query is longer than 20000 characters")
    kind = check_allowed(sql, "read")
    if kind == "select" and p.has_role("analyst"):
        _tool(p, "run_sql", {"sql": f"EXPLAIN {sql}", "limit": 1})
        if not empty_ok:
            if lost := lost_groups(sql):
                raise ValueError(
                    f"the rows do not say which {', '.join(lost)} they are for. Add it to the SELECT list, and check "
                    "that it is what the user asked to group by"
                )
            try:
                found = _tool(p, "run_sql", {"sql": sql, "limit": 1})["rows"]
            except ValueError:  # it takes too long, for example; the user can still want it
                found = True
            if not found:
                raise ValueError(
                    "the query runs but returns no rows. Check its joins and filters. If no rows is right, propose "
                    "exactly the same query again"
                )
    return {"title": _line(args.get("title") or "Query", 120), "sql": sql}


def _check_plans(p: Principal, planned: list[Any], name: str, models: dict[str, dict[str, Any]]) -> None:
    """Have the engine plan the model's SQL as the caller, so that a wrong table or column name goes back (ADR-0073).
    Not possible while a model it references has no table yet, or one without that model's newest columns."""
    mine = next(x for x in planned if x.model.name == name)
    for ref in mine.depends_on:
        ns, table = models[ref]["table"].split(".", 1)
        try:
            built = {c["name"].lower() for c in _tool(p, "describe_table", {"namespace": ns, "table": table})["schema"]}
        except ValueError:
            return
        if not {c.lower() for c in models[ref]["output_columns"] or []} <= built:
            return
    _tool(p, "run_sql", {"sql": f"EXPLAIN {mine.compiled}", "limit": 1})


def check_model(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A new SQL model, checked the way ``POST /projects/{project}/models`` will."""
    from . import transform as tf

    project = str(args.get("project") or "").strip()
    sql = str(args.get("sql") or "").strip().rstrip(";").strip()
    data = _tool(p, "list_models", {"project": project})
    if project not in data["projects"]:
        raise ValueError(f"unknown project {project!r}; projects are {data['projects']}")
    name = tf.validate_name(str(args.get("name") or ""))
    existing = [
        tf.ModelDef(name=m["model"], namespace=m["table"].split(".")[0], sql="SELECT 1") for m in data["models"]
    ]
    if any(m.name == name for m in existing):
        raise ValueError(f"model {name!r} already exists in project {project!r}; choose another name")
    planned = tf.plan([*existing, tf.ModelDef(name=name, namespace=tf.default_namespace(project), sql=sql)])
    _check_plans(p, planned, name, {m["model"]: m for m in data["models"]})
    return {"project": project, "name": name, "sql": sql, "description": _line(args.get("description"), 1000)}


def lost_columns(
    p: Principal, current: dict[str, Any], sql: str, unique_key: list[str], tests: list[dict[str, Any]]
) -> dict[str, Any]:
    """The columns that new SQL takes away from a model (an entry of list_models), the data tests that need them, and
    what else uses them (ADR-0068)."""
    from . import suggest_tests

    before, after = current["output_columns"], suggest_tests.output_columns(sql)
    removed = [c for c in before if c not in after] if before is not None and after is not None else []
    used_by: list[dict[str, Any]] = []
    if removed:
        ns, table = current["table"].split(".", 1)
        gone = {c.lower() for c in removed}
        for u in _tool(p, "table_usage", {"namespace": ns, "table": table})["used_by"]:
            hit = None if u["columns"] is None else [c for c in u["columns"] if c.lower() in gone]
            if hit is None or hit:
                used_by.append({**u, "columns": hit})
    lost = [c for c in unique_key if c in removed]
    if lost:
        raise ValueError(f"the model is incremental and its unique key needs the column(s) {lost}")
    return {
        "removed_columns": removed,
        "broken_tests": [t for t in tests if t.get("column") in removed],
        "used_by": used_by,
    }


def check_model_edit(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """New SQL for an existing model (ADR-0061), checked the way ``PUT /projects/{project}/models/{name}`` will.

    The result carries the current SQL for the diff, the columns and data tests the edit would break, and what else uses
    those columns (ADR-0068)."""
    from . import transform as tf

    project, name = str(args.get("project") or "").strip(), str(args.get("name") or "").strip()
    sql = str(args.get("sql") or "").strip().rstrip(";").strip()
    data = _tool(p, "list_models", {"project": project})
    if project not in data["projects"]:
        raise ValueError(f"unknown project {project!r}; projects are {data['projects']}")
    models = {m["model"]: m for m in data["models"]}
    current = models.get(name)
    if current is None:
        raise ValueError(f"model {name!r} not found in project {project!r}; its models are {sorted(models)}")
    if current["sql_truncated"]:
        raise ValueError(f"the SQL of {name!r} is too long to edit here; tell the user what to change in Transforms")
    if sql == current["sql"].strip().rstrip(";").strip():
        raise ValueError("the SQL is the same as the current SQL")
    defs = [
        tf.ModelDef(
            name=m["model"],
            namespace=m["table"].split(".")[0],
            sql=sql if m["model"] == name else "SELECT 1" if m["sql_truncated"] else m["sql"],
            materialization=m["materialization"],
            unique_key=tuple(m["unique_key"]),
        )
        for m in models.values()
    ]
    _check_plans(p, tf.plan(defs), name, models)
    return {
        "project": project,
        "name": name,
        "sql": sql,
        "base_sql": current["sql"],
        "summary": _line(args.get("summary"), 300),
        **lost_columns(p, current, sql, current["unique_key"], current["tests"]),
    }


COUNTY_COLUMN = re.compile(r"(^|_)county_(code|fips)$", re.I)
STATE_COLUMN = re.compile(r"(^|_)states?(_|$)", re.I)
NUMERIC = re.compile(r"INT|DOUBLE|FLOAT|REAL|DECIMAL", re.I)


def _chart_fields(chart: str, x: Any, y: Any, columns: list[dict[str, Any]]) -> tuple[Any, Any]:
    """Fill in the chart fields that a draft leaves out, when the query's columns allow only one reading (ADR-0079): the
    only column of a KPI, or the text column and the number of a two-column chart."""
    names = [c["name"] for c in columns]
    numbers = [c["name"] for c in columns if NUMERIC.search(str(c.get("type") or ""))]
    if chart == "kpi" and not y and len(names) == 1:
        return None, names
    if chart in ("bar", "line", "area", "map") and len(names) == 2 and len(numbers) == 1:
        label = next(n for n in names if n not in numbers)
        if x in (None, "", label) and y in ([], numbers):
            return label, numbers
    return x, y


def _places(x: str, columns: list[str]) -> Literal["countries", "us_states", "us_counties", "points"]:
    """What a drafted map shows. Coordinates in the query are there for a reason."""
    names = {c.lower() for c in columns}
    if {"latitude", "longitude"} <= names:
        return "points"
    if COUNTY_COLUMN.search(x):
        return "us_counties"
    return "us_states" if STATE_COLUMN.search(x) else "countries"


def _widget(
    p: Principal,
    w: Any,
    base: dict[str, Any] | None = None,
    own_y: bool = True,
    types: dict[str, str] | None = None,
) -> dict[str, Any]:
    """One checked widget. Raises ValueError with what to fix. No row values are returned to the model.

    ``base``: the chart settings to start from when changing a widget, so its series, aggregation and stacking stay.
    ``own_y``: the draft names its value fields, so a wrong one goes back instead of being filled in.
    ``types``: filled with the type of each column of the result."""
    from pydantic import ValidationError

    from .dashboards import ChartSpec, check_widget_sql

    if not isinstance(w, dict):
        raise ValueError("a widget is an object with title, sql and chart")
    title = _line(w.get("title"), 128)
    sql = str(w.get("sql") or "").strip().rstrip(";").strip()
    if not title or not sql:
        raise ValueError("title and sql are required")
    check_widget_sql(sql, "duckdb", "read", set())
    found = _tool(p, "run_sql", {"sql": sql, "limit": 1})["columns"]
    columns = [c["name"] for c in found]
    if types is not None:
        types.update({c["name"]: str(c.get("type") or "") for c in found})
    kind, x, y = w.get("chart") or "table", w.get("x"), w.get("y") or []
    x = x[0] if isinstance(x, list) and len(x) == 1 else x  # y is a list, so models make x one too
    y = [y] if isinstance(y, str) else y
    if not own_y and not set(y) & set(columns):  # the changed query has other columns
        x, y = (x if x in columns else None), []
    x, y = _chart_fields(str(kind), x, y, found)
    try:
        chart = ChartSpec(**{**(base or {}), "type": kind, "x": x, "y": y})
        # "CA" is Canada or California: the name of the column says which (ADR-0142).
        chart.places = _places(chart.x or "", columns) if kind == "map" else None
    except ValidationError as e:
        raise ValueError(f"{e.errors()[0]['msg']}; the columns of its query are {columns}") from None
    missing = [f for f in [chart.x, *chart.y, chart.series] if f and f not in columns]
    if missing:
        raise ValueError(f"chart fields {missing} are not columns of its query; the columns are {columns}")
    return {"title": title, "sql": sql, "chart": chart.model_dump()}


def _layout(widgets: list[dict[str, Any]]) -> None:
    """Place widgets left to right on the 12-column grid: small KPI tiles first, then charts two to a row."""
    widgets.sort(key=lambda w: w["chart"]["type"] != "kpi")  # stable: keeps the drafted order otherwise
    x = y = row_h = 0
    for w in widgets:
        width, height = (3, 2) if w["chart"]["type"] == "kpi" else (6, 4)
        if x + width > 12 or (row_h and row_h != height):
            x, y = 0, y + row_h
        w["position"] = {"x": x, "y": y, "w": width, "h": height}
        x, row_h = x + width, height


def check_dashboard(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A new dashboard. Every widget query is run as the caller, and all problems are reported together."""
    name = _line(args.get("name"), 128)
    drafts = args.get("widgets")
    if not name:
        raise ValueError("name is required")
    if not isinstance(drafts, list) or not 1 <= len(drafts) <= MAX_WIDGETS:
        raise ValueError(f"widgets is a list of 1 to {MAX_WIDGETS} widgets")
    widgets, errors = [], []
    for i, w in enumerate(drafts, 1):
        try:
            widgets.append(_widget(p, w))
        except ValueError as e:
            errors.append(f"widget {i}: {e}")
    if errors:
        raise ValueError("the draft was not accepted. " + "; ".join(errors))
    _layout(widgets)
    return {"name": name, "description": _line(args.get("description"), 1000), "widgets": widgets}


def check_dashboard_widget(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """One widget to add to a dashboard or to change on it (ADR-0062). What a change leaves out stays as it is. A draft
    that keeps nothing of the widget it names is a new widget beside it (ADR-0081): models mix the two up, and adding
    loses nothing."""
    found = _tool(p, "get_dashboard", {"dashboard_id": str(args.get("dashboard_id") or "")})
    if not found["can_edit"]:
        raise ValueError("the user may not change this dashboard; only its owner or an engineer can")
    out: dict[str, Any] = {"dashboard_id": found["id"], "dashboard": found["name"]}
    given = {k: args[k] for k in ("title", "sql", "chart", "x", "y") if args.get(k)}
    if not args.get("widget_id"):
        w = _widget(p, given)
        kpi = w["chart"]["type"] == "kpi"
        bottom = max((o["position"]["y"] + o["position"]["h"] for o in found["widgets"]), default=0)
        position = {"x": 0, "y": min(bottom, 1000), "w": 3 if kpi else 6, "h": 2 if kpi else 4}
        return {**out, "widget_id": None, **w, "position": position, "base": None}
    old = next((o for o in found["widgets"] if o["id"] == args["widget_id"]), None)
    if old is None:
        known = [{"id": o["id"], "title": o["title"]} for o in found["widgets"]]
        raise ValueError(f"no widget {args['widget_id']!r} on this dashboard; its widgets are {known}")
    if old["sql"] is None or old["engine"] != "duckdb":
        raise ValueError(
            f"widget {old['title']!r} uses a saved query, a metric or Trino; the user can change it on the dashboard"
        )
    chart = old["chart"]
    before = {"title": old["title"], "sql": old["sql"], "chart": chart["type"], "x": chart.get("x"), "y": chart["y"]}
    if all(given.get(k) not in (None, before[k]) for k in ("title", "sql", "chart")):
        return check_dashboard_widget(p, {k: v for k, v in args.items() if k != "widget_id"})
    merged = {**before, **given}
    if merged["chart"] in ("kpi", "table"):
        merged["x"] = None
    w = _widget(p, merged, base=chart, own_y="y" in given)
    base = {"title": old["title"], "sql": old["sql"], "chart": chart, "updated_at": old["updated_at"]}
    if (w["title"], w["sql"], w["chart"]) == (base["title"], base["sql"], {**w["chart"], **chart}):
        raise ValueError("nothing would change")
    return {**out, "widget_id": old["id"], **w, "position": None, "base": base}


def free_schedule_name(name: str) -> str:
    """The name, or the name with the first number that no schedule has yet."""
    from itertools import count

    from sqlalchemy import select

    from .db import Schedule, session_scope

    with session_scope() as db:
        taken = set(db.scalars(select(Schedule.name)))
    return next(n for n in (name if i == 1 else f"{name} {i}" for i in count(1)) if n not in taken)


def check_schedule(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A new cron schedule (ADR-0065), checked the way ``POST /schedules`` will."""
    from . import actions, loadable
    from .db import session_scope

    pipeline = str(args.get("pipeline") or "")
    if pipeline not in {x["name"] for x in _tool(p, "list_pipelines", {})["pipelines"]}:
        raise ValueError(f"unknown pipeline {pipeline!r}; call list_pipelines")
    params = args.get("params") if isinstance(args.get("params"), dict) else {}
    name, cron = _line(args.get("name"), 128), _line(args.get("cron"), 128)
    name = name or free_schedule_name(pipeline)  # models often leave it out, and people rarely say one
    timezone = str(args.get("timezone") or "UTC")
    with session_scope() as db:
        own = None if cron else loadable.refresh_plan(db, pipeline)
        if own:  # nobody named a time, and the source knows when new data comes (ADR-0129)
            cron, timezone, params = own["cron"], own["timezone"], {**own["params"], **params}
        return actions.check_schedule(name, pipeline, cron, timezone, params, db)


def check_question(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A question for the assistant to answer on a schedule (ADR-0070), checked the way ``POST /assistant/tasks`` will.
    Without a time zone the page uses the one of the user's browser, which the model does not know."""
    from .agent_tasks import check_cron

    question, cron = _line(args.get("question"), 2000), _line(args.get("cron"), 128)
    timezone = _line(args.get("timezone"), 64)
    if len(question) < 3:
        raise ValueError("question is required: what to ask each time, complete in itself")
    check_cron(cron, timezone or "UTC")
    return {"question": question, "cron": cron, "timezone": timezone or None}


def check_alert(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """An alert on a metric (ADR-0106), checked the way ``POST /metric-alerts`` will, with what it says now. Without a
    time zone the page uses the one of the user's browser."""
    from . import metric_alerts, metric_defs
    from .agent_tasks import check_cron

    name = _line(args.get("metric"), 63).lower()
    known = [m["name"] for m in _tool(p, "list_metrics", {})["metrics"]]
    if name not in known:
        raise ValueError(f"unknown metric {name!r}; metrics are {known[:50]}. An alert needs a metric")
    given = {k: v for k, v in args.items() if k in metric_alerts.AlertIn.model_fields and v not in (None, "")}
    try:
        a = metric_alerts.AlertIn.model_validate({**given, "metric": name})
    except ValidationError as e:
        first = e.errors()[0]
        raise ValueError(f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}".lstrip(": ")) from None
    if a.measure == "change_pct" and a.op == "below" and a.threshold > 0:
        raise ValueError(f"a fall of {a.threshold:g}% is a change below -{a.threshold:g}, so threshold is negative")
    check_cron(a.cron, a.timezone, what="a metric can be checked")

    def query(_p: Principal, metric: str, q: metric_defs.MetricQuery) -> dict[str, Any]:
        return _tool(p, "query_metric", {"metric": metric, **q.model_dump(exclude_none=True)})

    found = metric_alerts.measure(p, a, datetime.now(UTC).date(), query)
    return {
        "alert": a.model_dump(mode="json") | {"timezone": given.get("timezone")},
        "value": found.value,
        "compared": found.compared,
        "usual": found.usual,
        "reached": found.compared is not None and metric_alerts.reached(a, found.compared),
    }


def check_model_tests(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """Data tests to add to a SQL model (ADR-0065). Tests the model already has are left out."""
    from . import actions

    project, name = str(args.get("project") or "").strip(), str(args.get("model") or "").strip()
    data = _tool(p, "list_models", {"project": project})
    if project not in data["projects"]:
        raise ValueError(f"unknown project {project!r}; projects are {data['projects']}")
    m = next((m for m in data["models"] if m["model"] == name), None)
    if m is None:
        known = sorted(x["model"] for x in data["models"])
        raise ValueError(f"model {name!r} not found in project {project!r}; its models are {known}")
    tests = args.get("tests")
    new = actions.new_tests(name, m["output_columns"], m["tests"], tests if isinstance(tests, list) else [])
    return {"project": project, "model": name, "tests": new}


_NOTHING = ("", "none", "null", "n/a", "{}", "[]")
_FILLED = {"filter": (*_NOTHING, "true", "1=1"), "time_column": _NOTHING, "goal": _NOTHING, "unit": _NOTHING}


def check_metric(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A metric to define, or a change of one (ADR-0096), checked against its table like a connected app's request."""
    from . import actions
    from .db import session_scope

    name = re.sub(r"\W+", "_", str(args.get("name") or "").strip().lower()).strip("_")
    if not name:
        raise ValueError("name is required, for example net_revenue")
    fields = ("description", "table", "expression", "filter", "time_column", "dimensions", "lookups", "unit", "goal")
    given = {k: args[k] for k in fields if args.get(k) is not None}
    # Some models fill every field: "none" is no filter, and a goal of 0 no goal (ADR-0246).
    for k, words in _FILLED.items():
        if k in given and str(given[k]).strip().lower() in words:
            given[k] = "" if k in ("filter", "unit") else None
    if isinstance(given.get("goal"), dict) and not given["goal"].get("value"):
        del given["goal"]
    if "table" in given:
        given["table"] = str(given["table"]).removeprefix("lakehouse.")
    with session_scope() as db:
        return actions.check_metric(p, {**given, "name": name}, db)


def check_ai_columns(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A run of the pipeline ``ai_columns`` (ADR-0098), as a proposal to start it."""
    from . import ai_columns

    source = str(args.get("table") or "").strip().removeprefix("lakehouse.")
    params = {
        "source": source,
        "key": args.get("key"),
        "columns": _listed(args.get("read_columns")),
        "task": args.get("task"),
        "options": _listed(args.get("options")),
        "instruction": args.get("instruction") or "",
        "output": str(args.get("output") or f"{source}_ai").strip().removeprefix("lakehouse."),
    }
    params = ai_columns.pipeline.resolve_params(params)
    ns, table = ai_columns.parse(params).source.split(".", 1)
    types = {
        f["name"].lower(): f["type"] for f in _tool(p, "describe_table", {"namespace": ns, "table": table})["schema"]
    }
    missing = [c for c in (params["key"], *ai_columns.parse(params).columns) if c.lower() not in types]
    if missing:
        raise ValueError(f"unknown columns {missing}; the columns are {list(types)[:50]}")
    if types[params["key"].lower()] not in ai_columns.ID_TYPES:
        raise ValueError(f"key must be the column that identifies a row, not {params['key']}")
    what = {"classify": "Label", "extract": "Find values in", "write": "Write a short text about"}[params["task"]]
    return {"pipeline": "ai_columns", "params": params, "reason": f"{what} each row of {ns}.{table}."}


def _listed(value: Any) -> str:
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value or "")


def draft_table_docs(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """The assistant's own docs draft. A model that was asked to describe a column can put the text in the table's
    description, which would replace it, or add it there as one more sentence (ADR-0083)."""
    draft = check_table_docs(p, args)
    if draft["comment"] and not draft["columns"]:
        schema = _tool(p, "describe_table", {"namespace": draft["namespace"], "table": draft["table"]})["schema"]
        new = [s for s in re.split(r"(?<=[.!?])\s+", draft["comment"]) if s not in draft["base"][""]]
        for name in (f["name"] for f in schema):
            n = rf"[`'\"]?{re.escape(name)}[`'\"]?"
            about = re.compile(rf"(the\s+)?({n}\s+(column|field)\b|(column|field)\s+{n}(?!\w))", re.I)
            if any(about.match(s) for s in new):
                raise ValueError(
                    f"this text describes the column {name}, but comment describes the whole table. Leave comment out "
                    f"and give columns: {{{name!r}: the description}}"
                )
    return draft


def check_table_docs(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """New table and column descriptions (ADR-0065). ``base`` holds the current text of each one that changes, under
    its column name, or under an empty name for the table."""
    ns, table = str(args.get("namespace") or ""), str(args.get("table") or "")
    detail = _tool(p, "describe_table", {"namespace": ns, "table": table})
    now = {f["name"]: f["doc"] or "" for f in detail["schema"]}
    given = args.get("columns") if isinstance(args.get("columns"), dict) else {}
    unknown = sorted(set(given) - set(now))
    if unknown:
        raise ValueError(f"unknown columns {unknown[:5]}; the columns are {list(now)[:50]}")
    columns = {k: _line(v, 500) for k, v in given.items()}
    columns = {k: v for k, v in columns.items() if v and v != now[k]}
    base = {k: now[k] for k in columns}
    comment, was = _line(args.get("comment"), 1000), detail["properties"].get("comment", "")
    if comment and comment != was:
        base[""] = was
    if not base:
        raise ValueError("nothing would change; give a new comment or new column descriptions")
    return {
        "namespace": ns,
        "table": table,
        "comment": comment if "" in base else None,
        "columns": columns,
        "base": base,
    }
