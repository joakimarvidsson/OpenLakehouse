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
- To explain a pipeline run, especially a failed one, call get_run and read its step errors and last log lines;
  say what failed, the likely cause, and what to check or change.
- Be brief and concrete: answer in a few sentences or a small table, and say which tables you used.
"""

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


def tool_specs(p: Principal) -> list[dict[str, Any]]:
    specs = [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
        for t in mcp.visible_tools(p)
    ]
    specs.append(PROPOSE_QUERY)
    if p.has_role("engineer"):
        specs.append(PROPOSE_RUN)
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
    if name == "propose_pipeline_run" and p.has_role("engineer"):
        pipeline = str(args.get("pipeline") or "")
        known = {x["name"] for x in mcp.call_tool(p, {"name": "list_pipelines"})["structuredContent"]["pipelines"]}
        if pipeline not in known:
            return f"Error: unknown pipeline {pipeline!r}; call list_pipelines"
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        reason = str(args.get("reason") or "")[:300]
        turn.proposals.append({"kind": "pipeline_run", "pipeline": pipeline, "params": params, "reason": reason})
        return "Proposed. The run starts only if the user approves it."
    return f"Error: unknown tool {name!r}"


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
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM.format(name=p.username, role=p.role)},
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
