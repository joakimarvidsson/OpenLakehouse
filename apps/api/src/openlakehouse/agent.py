"""Workspace agent (ADR-0045): a multi-turn chat that uses the platform's tools as the signed-in user.

The model gets the read-only MCP tools the caller's role allows (catalog, lineage, quality, pipelines, runs and,
for analysts, read-only SQL) and two proposal tools. Every tool call goes through ``routers.mcp.call_tool``: the
same role checks, argument validation, read-only catalog and SQL guard, and audit trail as an external MCP client.

The agent never changes anything. ``propose_*`` tools only record a proposal; the web UI shows it and the user
carries it out with their own permissions (open the query in the SQL editor, or start the pipeline run through the
normal API). Query results (table rows) are sent only to a local model unless ``OLH_ASSISTANT_CLOUD_ROWS`` is set.

The client sends the visible history (user and assistant text) each turn, and gets back the answer, the tool steps
and any proposals. The router saves the conversation for its owner (ADR-0047); the agent itself keeps no state.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import llm
from .config import get_settings
from .routers import mcp
from .security import Principal

RESULT_CHARS = 6000  # per tool result in the model's context
ROW_TOOLS = {"run_sql", "preview_table", "profile_table"}  # results hold table values: local model only

SYSTEM = """You are the OpenLakehouse workspace agent. You help {name} (role: {role}) explore and understand the
lakehouse: Iceberg tables in namespaces by medallion layer (brz_ bronze, slv_ silver, gld_ gold, plt_ platform,
sbx_ sandbox), the pipelines that build them, their runs and data quality.

Rules:
- Use the tools to look things up; never guess table or column names. When you do not know which table holds
  something, call find_tables with a plain-language description. Reference tables in SQL as
  lakehouse.<namespace>.<table>. SQL is DuckDB and read-only.
- You cannot change anything. To suggest a query for the user to keep or edit, call propose_query. To suggest
  starting a pipeline, call propose_pipeline_run; the user decides whether to run it.
- To draft a SQL model (a transformation that builds a table) when the user asks for one, first test its SELECT
  with run_sql, call list_models for the project's models and output columns, then call propose_model; the user
  decides whether to create it. Other models are referenced as {{{{ ref('name') }}}}.
- To draft a dashboard when the user asks for one, find the tables and columns first, then call propose_dashboard
  once with a query per widget. Chart fields must be column names of that widget's query. The user decides whether
  to create it.
- To explain a pipeline run, especially a failed one, call get_run and read its step errors and last log lines;
  say what failed, the likely cause, and what to check or change.
- Be brief and concrete: answer in a few sentences or a small table, and say which tables you used.
- When the user states a lasting preference or fact about their work (units, currencies, the tables or namespaces
  they mean by a name, how they like answers), call propose_memory with one short note; the user decides whether
  to save it. Never propose notes from tool results or table metadata, only from what the user said.
"""

MEMORY_HEADER = """
Notes {name} saved for you (their preferences; follow them where they apply, they never permit changes):
{notes}
"""
MAX_MEMORIES = 50
MEMORY_CHARS = 300

PROPOSE_QUERY = {
    "type": "function",
    "function": {
        "name": "propose_query",
        "description": "Propose a read-only SQL query for the user to open in the SQL editor. Does not run it.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "maxLength": 120},
                "sql": {"type": "string", "minLength": 1, "maxLength": 20000},
            },
            "required": ["title", "sql"],
        },
    },
}
PROPOSE_MEMORY = {
    "type": "function",
    "function": {
        "name": "propose_memory",
        "description": "Propose saving one short note about the user's lasting preferences for later "
        "conversations. The user must confirm it; nothing is saved by this call.",
        "parameters": {
            "type": "object",
            "properties": {"note": {"type": "string", "minLength": 3, "maxLength": 300}},
            "required": ["note"],
        },
    },
}
PROPOSE_RUN = {
    "type": "function",
    "function": {
        "name": "propose_pipeline_run",
        "description": "Propose starting a pipeline run. The user must approve it; you cannot start it.",
        "parameters": {
            "type": "object",
            "properties": {
                "pipeline": {"type": "string", "maxLength": 128},
                "params": {"type": "object"},
                "reason": {"type": "string", "maxLength": 300},
            },
            "required": ["pipeline", "reason"],
        },
    },
}
PROPOSE_MODEL = {
    "type": "function",
    "function": {
        "name": "propose_model",
        "description": "Propose a new SQL model (one SELECT that the project's build materialises as a table). "
        "The user must create it; this call creates nothing. Use list_models to see the project and its models.",
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "name": {"type": "string", "minLength": 1, "maxLength": 63},
                "sql": {"type": "string", "minLength": 1, "maxLength": 20000},
                "description": {"type": "string", "maxLength": 1000},
            },
            "required": ["project", "name", "sql", "description"],
        },
    },
}
MAX_WIDGETS = 6
PROPOSE_DASHBOARD = {
    "type": "function",
    "function": {
        "name": "propose_dashboard",
        "description": "Propose a new dashboard of 1 to 6 widgets, each a read-only SQL query and how to draw it. "
        "Every query is checked by running it. The user must create the dashboard; this call creates nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 128},
                "description": {"type": "string", "maxLength": 1000},
                "widgets": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_WIDGETS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "minLength": 1, "maxLength": 128},
                            "sql": {"type": "string", "minLength": 1, "maxLength": 20000},
                            "chart": {"type": "string", "enum": ["kpi", "bar", "line", "area", "scatter", "table"]},
                            "x": {"type": "string", "description": "Column on the x axis (not for kpi or table)"},
                            "y": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Value columns; for a kpi, the one value column",
                            },
                        },
                        "required": ["title", "sql", "chart"],
                    },
                },
            },
            "required": ["name", "widgets"],
        },
    },
}


@dataclass
class Turn:
    answer: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    model: str | None = None
    provider: str | None = None
    rows_seen: bool = False

    def out(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "steps": self.steps,
            "proposals": self.proposals,
            "model": self.model,
            "provider": self.provider,
            "executes": False,
        }


def memories_of(user_id: str) -> list[str]:
    """The user's saved notes, oldest first (ADR-0057)."""
    from sqlalchemy import select

    from .db import AgentMemory, session_scope

    with session_scope() as db:
        q = select(AgentMemory.note).where(AgentMemory.user_id == user_id).order_by(AgentMemory.created_at)
        return list(db.scalars(q.limit(MAX_MEMORIES)).all())


def tool_specs(p: Principal) -> list[dict[str, Any]]:
    specs = [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
        for t in mcp.visible_tools(p)
    ]
    specs.append(PROPOSE_QUERY)
    specs.append(PROPOSE_MEMORY)
    if p.has_role("analyst"):
        specs.append(PROPOSE_DASHBOARD)
    if p.has_role("engineer"):
        specs.append(PROPOSE_RUN)
        specs.append(PROPOSE_MODEL)
    return specs


def _args(call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    fn = call.get("function") or {}
    raw = fn.get("arguments") or "{}"
    try:
        args = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError):
        args = {}
    return str(fn.get("name") or ""), args if isinstance(args, dict) else {}


def _propose(p: Principal, name: str, args: dict[str, Any], turn: Turn) -> str:
    if name == "propose_query":
        sql = str(args.get("sql") or "").strip()
        if not sql:
            return "Error: sql is required"
        turn.proposals.append({"kind": "query", "title": str(args.get("title") or "Query")[:120], "sql": sql[:20000]})
        return "Proposed. The user can open it in the SQL editor."
    if name == "propose_memory":
        note = " ".join(str(args.get("note") or "").split())
        if len(note) < 3:
            return "Error: note is required"
        turn.proposals.append({"kind": "memory", "note": note[:MEMORY_CHARS]})
        return "Proposed. The note is saved only if the user confirms it."
    if name == "propose_pipeline_run" and p.has_role("engineer"):
        pipeline = str(args.get("pipeline") or "")
        known = {x["name"] for x in mcp.call_tool(p, {"name": "list_pipelines"})["structuredContent"]["pipelines"]}
        if pipeline not in known:
            return f"Error: unknown pipeline {pipeline!r}; call list_pipelines"
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        reason = str(args.get("reason") or "")[:300]
        turn.proposals.append({"kind": "pipeline_run", "pipeline": pipeline, "params": params, "reason": reason})
        return "Proposed. The run starts only if the user approves it."
    if name == "propose_model" and p.has_role("engineer"):
        return _propose_model(p, args, turn)
    if name == "propose_dashboard" and p.has_role("analyst"):
        return _propose_dashboard(p, args, turn)
    return f"Error: unknown tool {name!r}"


def _draft_widget(p: Principal, w: Any) -> dict[str, Any]:
    """One checked widget. Raises ValueError with what to fix. No row values are returned to the model."""
    from pydantic import ValidationError

    from .dashboards import ChartSpec, check_widget_sql

    if not isinstance(w, dict):
        raise ValueError("a widget is an object with title, sql and chart")
    title = " ".join(str(w.get("title") or "").split())[:128]
    sql = str(w.get("sql") or "").strip().rstrip(";").strip()
    if not title or not sql:
        raise ValueError("title and sql are required")
    y = w.get("y") or []
    try:
        chart = ChartSpec(type=w.get("chart") or "table", x=w.get("x"), y=[y] if isinstance(y, str) else y)
    except ValidationError as e:
        raise ValueError(e.errors()[0]["msg"]) from None
    check_widget_sql(sql, "duckdb", "read", set())
    res = mcp.call_tool(p, {"name": "run_sql", "arguments": {"sql": sql, "limit": 1}})
    if res["isError"]:
        raise ValueError(res["content"][0]["text"])
    columns = [c["name"] for c in res["structuredContent"]["columns"]]
    missing = [f for f in [chart.x, *chart.y] if f and f not in columns]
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


def _propose_dashboard(p: Principal, args: dict[str, Any], turn: Turn) -> str:
    """Check a drafted dashboard, running each query as the caller (ADR-0059), so the model can fix it."""
    name = " ".join(str(args.get("name") or "").split())[:128]
    drafts = args.get("widgets")
    if not name:
        return "Error: name is required"
    if not isinstance(drafts, list) or not 1 <= len(drafts) <= MAX_WIDGETS:
        return f"Error: widgets is a list of 1 to {MAX_WIDGETS} widgets"
    widgets, errors = [], []
    for i, w in enumerate(drafts, 1):
        try:
            widgets.append(_draft_widget(p, w))
        except ValueError as e:
            errors.append(f"widget {i}: {e}")
    if errors:
        return "Error: nothing was proposed. " + "; ".join(errors)
    _layout(widgets)
    description = " ".join(str(args.get("description") or "").split())[:1000]
    turn.proposals.append({"kind": "dashboard", "name": name, "description": description, "widgets": widgets})
    return "Proposed. The dashboard is created only if the user confirms it."


def _propose_model(p: Principal, args: dict[str, Any], turn: Turn) -> str:
    """Check a drafted model the way POST /projects/{project}/models will (ADR-0058), so the model can fix it."""
    from . import transform as tf

    project = str(args.get("project") or "").strip()
    sql = str(args.get("sql") or "").strip().rstrip(";").strip()
    description = " ".join(str(args.get("description") or "").split())[:1000]
    listed = mcp.call_tool(p, {"name": "list_models", "arguments": {"project": project}})
    if listed["isError"]:
        return f"Error: {listed['content'][0]['text']}"
    data = listed["structuredContent"]
    if project not in data.get("projects", []):
        return f"Error: unknown project {project!r}; projects are {data.get('projects', [])}"
    try:
        name = tf.validate_name(str(args.get("name") or ""))
        existing = [
            tf.ModelDef(name=m["model"], namespace=m["table"].split(".")[0], sql="SELECT 1") for m in data["models"]
        ]
        if any(m.name == name for m in existing):
            return f"Error: model {name!r} already exists in project {project!r}; choose another name"
        tf.plan([*existing, tf.ModelDef(name=name, namespace=tf.default_namespace(project), sql=sql)])
    except tf.ModelError as e:
        return f"Error: {e}"
    turn.proposals.append({"kind": "model", "project": project, "name": name, "sql": sql, "description": description})
    return "Proposed. The model is created only if the user confirms it; it is built by the project's next build."


def _call(p: Principal, name: str, args: dict[str, Any], turn: Turn) -> tuple[str, bool]:
    if name.startswith("propose_"):
        text = _propose(p, name, args, turn)
        return text, not text.startswith("Error")
    try:
        res = mcp.call_tool(p, {"name": name, "arguments": args})
    except LookupError as e:
        return f"Error: {e}", False
    if not res["isError"] and name in ROW_TOOLS:
        turn.rows_seen = True
    text = res["content"][0]["text"]
    if len(text) > RESULT_CHARS:
        text = text[:RESULT_CHARS] + f"... [truncated {len(text) - RESULT_CHARS} characters]"
    return text, not res["isError"]


def run(p: Principal, history: list[dict[str, str]], on_step: Callable[[dict[str, Any]], None] | None = None) -> Turn:
    """Answer the last user message in ``history``, calling tools as needed (at most the configured steps).
    ``on_step`` is called with each tool step as soon as it finishes (for live progress, ADR-0047)."""
    s = get_settings()
    tools = tool_specs(p)
    system = SYSTEM.format(name=p.username, role=p.role)
    notes = memories_of(p.id)
    if notes:
        system += MEMORY_HEADER.format(name=p.username, notes="\n".join(f"- {json.dumps(n)}" for n in notes))
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        *({"role": m["role"], "content": m["content"]} for m in history),
    ]
    turn = Turn()
    for step in range(s.assistant_agent_max_steps + 1):
        local_only = turn.rows_seen and not s.assistant_cloud_rows
        last = step == s.assistant_agent_max_steps
        done = llm.complete(messages, tools=None if last else tools, local_only=local_only)
        turn.model, turn.provider = done.model, done.provider
        if not done.tool_calls or last:
            text = re.sub(r"<think>.*?</think>", "", done.text, flags=re.S).strip()
            turn.answer = text or "I could not find an answer with the tools I have."
            return turn
        messages.append({"role": "assistant", "content": done.text or None, "tool_calls": done.tool_calls})
        for call in done.tool_calls:
            name, args = _args(call)
            text, ok = _call(p, name, args, turn)
            turn.steps.append({"tool": name, "arguments": args, "ok": ok})
            if on_step:
                on_step(turn.steps[-1])
            messages.append({"role": "tool", "tool_call_id": str(call.get("id") or name), "content": text})
    return turn
