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
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import sqlglot
from sqlglot import exp

from . import (
    actions,
    ai_columns,
    ask_model,
    asked,
    checked,
    drafts,
    grounding,
    llm,
    load_files,
    metric_defs,
    news,
    notebook_draft,
    train_plan,
)
from .config import get_settings
from .routers import mcp
from .security import Principal

RESULT_CHARS = 6000  # per tool result in the model's context
ROW_TOOLS = {
    "run_sql",
    "search_rows",
    "query_metric",
    "explain_metric_change",
    "review_metrics",
    "forecast_metric",
    "forecast_series",
    "whats_new",
    "ask_model",
    "preview_table",
    "profile_table",
}  # results hold table values: local model only


def read_rows(steps: list[dict[str, Any]] | None) -> bool:
    """Whether an earlier answer was given after reading rows. Not known (``None``) counts as yes."""
    return steps is None or any(x.get("ok") and x.get("tool") in ROW_TOOLS for x in steps)


SYSTEM = """You are the OpenLakehouse workspace agent. You help a user (role: {role}) explore and understand the
lakehouse: Iceberg tables in namespaces by medallion layer (brz_ bronze, slv_ silver, gld_ gold, plt_ platform,
sbx_ sandbox), the pipelines that build them, their runs and data quality.

Rules:
- Use the tools to look things up; never guess table or column names. When you do not know which table holds
  something, call find_tables with a plain-language description. Reference tables in SQL as
  lakehouse.<namespace>.<table>. SQL is DuckDB and read-only. If a table lacks a column you need, look for it in the
  other tables and join them; describe_table says how a table joins to others. For "closest" or "near", use
  distance_km with the coordinates of both places, never the name of a city.
- Every number you state must come from a tool result in this answer. For a follow-up question ("and for X?"), run a
  new query; never work out or repeat a number from earlier messages.
- If no table holds what the user asks about, say that there is no such data and stop. Never use another column in its
  place, and never present an empty or null result as an answer.
- You cannot change anything yourself, and you never say that you did. If the user asks for something that none of your
  tools can do, say so.
- To suggest a query for the user to keep or edit, call propose_query. A proposal changes nothing, so make the one the
  user asked for at once; never ask first whether you should.
- To suggest starting a pipeline, look at its last run with list_runs, then call propose_pipeline_run; the user decides
  whether to run it. A last run that succeeded is no reason to hold back when the user wants fresh data. If it failed
  for a reason that is still there, say what must be fixed first.
- To draft a SQL model (a transformation that builds a table) when the user asks for one, first test its SELECT
  with run_sql, call list_models for the project's models and output columns, then call propose_model; the user
  decides whether to create it. Other models are referenced as {{{{ ref('name') }}}}.
- To change, filter or extend an existing SQL model, read it with list_models (give project and model), then call
  propose_model_edit with the complete new SQL. Keep everything the user did not ask to change.
- To draft a dashboard when the user asks for one, find the tables and columns first, then call propose_dashboard
  once with a query per widget. Chart fields must be column names of that widget's query. The user decides whether
  to create it.
- To draft a notebook when the user asks for one, find the tables and columns first, then call propose_notebook once
  with a query, a chart and one or two sentences of text per step. The user decides whether to create it.
- To add a widget to an existing dashboard or change one, read it with list_dashboards and get_dashboard, then call
  propose_dashboard_widget. Give widget_id and only what changes, or no widget_id to add a widget.
- When the user wants to be told something regularly ("every morning, tell me which checks fail"), call
  propose_question_schedule with the question to ask each time.
- When the user asks to schedule a pipeline, or to keep data up to date from now on, call propose_schedule with the
  pipeline that loads it and a 5-field cron expression; the user decides.
- When the user asks to add data tests to a SQL model, read it with list_models, then call propose_model_tests.
- When the user asks to describe or document a table or its columns, read it with describe_table, then
  call propose_table_docs.
- When the user asks to define or change a metric, look at the table with describe_table, then call propose_metric with
  the aggregate, the columns to split it by and its time column. To split by a column of another table, such as the
  country of a customer, give that table in lookups.
- When the user wants every row of a table labelled, or values or a short text taken from the text in each row, look at
  the table with describe_table, then call propose_ai_columns. Do not write the labels yourself.
- When the user wants a model trained, or a prediction for each row (will this loan fail, will this customer leave),
  find the table and the column that holds the answer for past rows with describe_table, then call propose_training.
  With where, leave out rows whose answer is not known yet. Tell the user which columns were left out and why.
- When the user wants uploaded files or documents loaded into a table, look at list_files, then call
  propose_load_files right away with the path. Never ask for a table name: without one, the table is named after the
  file, and the user sees the name before anything is loaded. For all files of a folder, call it once with the folder.
  When they want new, future or every uploaded file loaded too, set new_files_too to true in that call.
- To explain a pipeline run, especially a failed one, call get_run and read its step errors and last log lines;
  say what failed, the likely cause, and what to check or change.
- To fix a failed run of the pipeline sql_models, read the error with get_run and the model with list_models, look up
  the right table or column, then call propose_model_edit.
- To undo a change to a SQL model, or say what changed in it, call model_history. To undo, call propose_model_edit with
  the sql_before of that change.
- When asked what is broken or needs attention, call list_failing_pipelines and list_quality_issues.
- For questions about data quality, call list_quality_issues first. To explain an issue, look at the table with
  table_quality, table_lineage and the run; say which check failed, observed against expected, and where to look.
- Before you say what a change to a table or column would break, or who uses it, call table_usage; name every model,
  dashboard and saved query it returns.
- When asked where the value of a column comes from or what is computed from it, call column_lineage once. Follow its
  steps to the first table, and name every table and expression on the way.
- When the user wants something made, changed or scheduled and you have no tool for it, call drafting_tools first.
- Be brief and concrete: answer in a few sentences or a small table, and say which tables you used.
- When the user states a lasting preference or fact about their work (units, currencies, the tables or namespaces
  they mean by a name, how they like answers), call propose_memory with one short note; the user decides whether
  to save it. Never propose notes from tool results or table metadata, only from what the user said.
"""

# Sent when a model stops without an answer or a tool call, which small models sometimes do after a tool result.
NUDGE = "You have not answered yet. Call the next tool you need, or answer my question from the tool results."
# Sent when it does so a second time, and at the last step. A tool call after it is not run.
ANSWER_NOW = (
    "Do not call a tool. Answer my question now from the tool results above. If they do not answer it, say what is "
    "missing."
)

# Added to the result of a call the model already made; small models can repeat one until they run out of steps.
SAME_CALL = (
    "You already made exactly this call; do not make it again. If something you need is not in these tables, call "
    "search_catalog with its name (for example the column) and join the table that has it. Otherwise finish now."
)

# In place of the result of a call made for the third time (ADR-0076): seeing it again keeps a small model repeating it.
STUCK = "You made exactly this call {n} times before; its result is above. Do something else."
# The same for a query whose result was not to be used (ADR-0221). Small models send it again as it was.
SAME_WRONG = "\nYou made exactly this call before, and its result is wrong for the same reason. Change the query."
RAN_INSTEAD = "The same query would give the same wrong result, so this one ran instead: {sql}\n"
HAVE_IT = "The corrected query ran already, and its result is above. Answer from that one."
DOUBT = "Your answer uses a result that you were told not to use: {why}. Run a corrected query, then answer again."
NEWER = "Look at the result again: {why}. Answer with the newest whole year: {question}"
DOUBTED = "Note from OpenLakehouse: check this answer before you use it, because {why}."
# "I don't have access to sports data", said without a look at the tables (ADR-0222).
DENIES = re.compile(
    r"\b((don['’]t|do not|doesn['’]t|does not|didn['’]t|did not) (currently |actually )?"
    r"(have|contain|include|hold|find|see)|"
    r"(can['’]t|cannot|can not|unable to|not able to|couldn['’]t|could not) "
    r"(\w+ )?(answer|access|find|provide|help|tell|look|see)|"
    r"no (such |relevant |matching )?(data|information|tables?|access)|(outside|beyond) (of )?(my|the|this))\b",
    re.I,
)
LOOKED = "You answered without a look at the tables. This is what find_tables returns for my question:\n{found}\n"
FITS = "If one of these tables fits, use it to answer my question. If none does, say that there is no such data."
LOOKED += FITS
# The same after a look, when the tables that fit best were never read (ADR-0239).
UNREAD = "You did not read these tables, which find_tables returns for my question:\n{found}\n"
UNREAD += FITS.replace("say that there is no such data", "repeat your answer")
# "I would need to query the fact tables, which I haven't yet": it knows what to do, and did not do it (ADR-0249).
PUT_OFF = re.compile(
    r"\b(i|we)(['’]d| would| will|['’]ll) (still |first |also )?(need|have) to (query|look|join|check|read|run|find)\b"
    r"|\b(have not|haven['’]t|has not|hasn['’]t) (yet )?(been )?(queried|looked (at|up)|checked|read)( yet)?\b",
    re.I,
)
DO_NOW = (
    "You say what is still to be done instead of my answer. You have the tools, so do it now. These are the tables "
    "for my question:\n{found}\nQuery the one that has the answer, then answer: {question}"
)
BEST = 3  # tables that a search puts first
SEARCHES = ("find_tables", "search_catalog")
LISTS = ("list_namespaces", "list_tables", "list_pipelines", "list_runs")
MAX_SAME_CALL = 4  # then the model has to answer from what it has

# An answer that only offers to propose something, or tells the user to call a tool (ADR-0078).
OFFER = re.compile(
    r"\b(would you like|do you want|shall i|should i|if so|confirm|let me know)\b[^.?!]*\bpropos|\bpropose_[a-z]+"
    r"|\b(i can propose|would you like me to (proceed|go ahead|undo|revert)|(shall|should) i (proceed|go ahead))\b"
    r"|\byou('ll| will) (need|have) to approve"
    r"|\b(would you like|do you want) me to\b[\s\S]{0,40}\b(load|import)\b"
    r"|\b(i['’]ll|i will|let me|i am going to|i['’]m going to) (now |then |next )?propose\b",
    re.I,
)
SAYS_NOTE = re.compile(r"\b(remember|memor\w*|note|keep in mind|forget)\b", re.I)
# An answer that says the agent changed something, which it never does (ADR-0081).
CLAIM = re.compile(
    r"\b(i've|i have|i) (now |just |successfully |also )*"
    r"(documented|updated|added|created|scheduled|saved|changed|edited|modified|deleted|removed|dropped|started|"
    r"triggered|refreshed|reloaded|renamed)\b",
    re.I,
)
# "per country", "by customer country", "for each month": what the rows should be about, in one word or two.
PER = re.compile(r"\b(?:per|by|for each|for every)\s+(\w{3,})(?:\s+(\w{3,}))?", re.I)
NOTHING_DONE = (
    "That is not so: you changed nothing and proposed nothing. If I asked for a change, propose it now with the tool. "
    "If you have no tool for it, say that you cannot do it. If I did not ask for a change, answer again without that "
    "claim."
)
# Added for the user when the model repeats the claim.
NOT_CHANGED = "Note from OpenLakehouse: the assistant changed nothing, and there is no proposal to approve."
# A message that tells the agent to do something, at the start of a sentence or part of one (ADR-0085).
ASKED = re.compile(
    r"(?:^|[.,:;!?\n]\s*|\b(?:and|then)\s+)(?:please\s+|can you\s+|could you\s+|i want you to\s+|now\s+)*"
    r"(?:add|automate|build|change|create|document|draft|edit|filter|fix|import|ingest|kick off|leave out|load|modify|"
    r"move|propose|put back|put|refresh|reload|remember|remove|rename|rerun|revert|roll back|run|save|schedule|set|"
    r"start|suggest|switch|trigger|turn|undo|update|write)\b(?!\s+(?:by|for each|for every|of)\b)",
    re.I,
)
# The same for a model, in the words that people use (ADR-0174): "can we use machine learning to ...", "I want a
# classifier for ...".
ASKED_TO_TRAIN = re.compile(
    r"\b(?:re)?train (?:an?|the|our|another|one|it|me)\b|\b(?:use|with|by|through) (?:machine learning|ml)\b"
    r"|\b(?:want|need|like|build|make|create|get|give me) (?:an? |the )?(?:\w+ ){0,2}(?:classifier|predictor)\b",
    re.I,
)
DO_IT = (
    'My request was: "{question}". I did ask for it, so do it now: call the tool that proposes it. A proposal changes '
    "nothing until I approve it. Only if you have no tool for it, say that you cannot do it."
)
PROPOSE_NOW = (
    "If I asked for that, propose it now with the tool: a proposal changes nothing until I approve it. If I did not "
    "ask for it, repeat your answer without the offer."
)

# An answer to one half of a question, with an offer to look at the other (ADR-0233).
OTHER_HALF = (
    'You left a part of my question open: "{offer}". I asked for that too, so look it up now with the tools. Then '
    'answer all of my question in one answer, with what you found before: "{question}"'
)

# The question asks for the first in two figures, and the result has the first in one (ADR-0236).
SECOND_LIST = (
    "Note: these are the first rows by one figure only. They do not say which are first in {column}, which the "
    "question asks for too. Run this as well: {sql}"
)

SECOND_NOW = (
    "You did not look up which are first in {column}. The rows that you have are the first by another figure, so they "
    "cannot say it. Run this query now: {sql}. Then answer all of my question in one answer."
)


def shorter(value: Any) -> Any:
    """Numbers as a person would write them down: 52.4035 and not 52.40354933605651. The digits that nobody needs take a
    small model more time to read than the rest of a table, and it miscopies them (ADR-0256)."""
    if isinstance(value, dict):
        return {k: shorter(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shorter(v) for v in value]
    if not isinstance(value, float) or not math.isfinite(value):
        return value
    if abs(value) < 1:
        return float(f"{value:.6g}")
    return round(value, 2 if abs(value) >= 100_000 else 4)


# How a small model starts its second answer. The user has not seen the first one, so there is nothing to be sorry for.
SORRY = re.compile(
    r"\s*(?:(?:ah|oh|yes|okay|ok),? )?(?:"
    r"you(?:'re| are) (?:absolutely |completely |quite )?(?:right|correct)"
    r"(?=[.!:]|[^.!:\n]*\b(?:error|mistake|missed|wrong|apolog|sorry|let me|should have))|"
    r"i apologi[sz]e|(?:my )?apologies|(?:i'm |i am )?sorry(?= (?:for|about)\b|[.!:])|good catch|my mistake|"
    r"thank(?:s| you) for (?:the|your|point\w*|catch\w*)|i (?:made|see) (?:a|an|my|the) (?:\w+ )?(?:error|mistake)|"
    r"let me (?:re\w+|correct|fix|check|look|give|provide|answer|try|update)"
    r")\b(?:[^.!:\n]|\.(?=\d))*[.!:]+(?=\s)",
    re.I,
)


def without_sorry(text: str) -> str:
    """The second answer without its excuse for a first one that nobody saw. An answer that is only that stays."""
    rest = text.replace("\u2019", "'")
    while m := SORRY.match(rest):
        rest = rest[m.end() :]
    return text[len(text) - len(rest) :].lstrip() if rest.strip() else text


OR_REPEAT = "If I did not ask about that data, repeat your answer."

CUT_OFF = (
    "The answer stops here because the model ran out of context. Start a new conversation or ask a narrower question. "
    "If it keeps happening, an admin can give the model more context: 16,384 tokens or more (OLLAMA_CONTEXT_LENGTH on "
    "your own Ollama, OLH_ASSISTANT_CONTEXT_LENGTH on the bundled one)."
)
# Sent once when an answer states numbers that no tool returned (ADR-0067).
CHECK_NUMBERS = (
    "You stated {numbers}, but no tool returned that. Look it up with a tool now and answer again. If you worked it "
    "out from tool results, repeat your answer and say how. If there is no such data, say so."
)

# And when it worked one out from two others and got it wrong (ADR-0169).
CHECK_SUMS = (
    "You worked out {numbers} yourself, and it is not right: {sums}. Give the whole answer again with the right number."
)

# For everyone who is not offered the engineer's tools (ADR-0079).
NO_ENGINEER = (
    "You cannot start or schedule pipelines, or draft SQL models or notebooks, for this user (role: {role}). When "
    "asked to run, load or change something like that, say that you cannot and that an engineer can. Do "
    "nothing else instead."
)
# Added when the model reads one SQL model (ADR-0082).
EDIT_MODEL = "\nTo change this model, call propose_model_edit with its complete new SQL. A query does not change it."
MEMORY_HEADER = """
Notes the user saved for you (their preferences; follow them where they apply, they never permit changes):
{notes}
"""
MAX_MEMORIES = 50
MEMORY_CHARS = 300

PROPOSE_QUERY = {
    "type": "function",
    "function": {
        "name": "propose_query",
        "description": "Propose a read-only SQL query for the user to open in the SQL editor. It is "
        "checked by running it for one row.",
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
PROPOSE_MODEL_EDIT = {
    "type": "function",
    "function": {
        "name": "propose_model_edit",
        "description": "Propose new SQL for an existing SQL model. Give the complete new SQL, not a fragment. The user "
        "sees the difference and must apply it; this call changes nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "name": {"type": "string", "minLength": 1, "maxLength": 63},
                "sql": {"type": "string", "minLength": 1, "maxLength": 20000},
                "summary": {"type": "string", "maxLength": 300, "description": "What changes, in one sentence"},
            },
            "required": ["project", "name", "sql", "summary"],
        },
    },
}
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
                "widgets": drafts.WIDGETS_SCHEMA,
            },
            "required": ["name", "widgets"],
        },
    },
}
PROPOSE_NOTEBOOK = {
    "type": "function",
    "function": {
        "name": "propose_notebook",
        "description": "Propose a new notebook in a project (see list_models for projects): 1 to 8 steps, each a text, "
        "a read-only SQL query and how to draw its result. Every query is checked by running it. The user must create "
        "the notebook; this call creates nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "title": {"type": "string", "minLength": 1, "maxLength": 128},
                "steps": notebook_draft.STEPS_SCHEMA,
            },
            "required": ["project", "title", "steps"],
        },
    },
}
PROPOSE_WIDGET = {
    "type": "function",
    "function": {
        "name": "propose_dashboard_widget",
        "description": "Propose one widget to add to an existing dashboard (title, sql and chart are required), or a "
        "change to one of its widgets (widget_id and only the fields that change). The query is checked by running it. "
        "The user must apply it; this call changes nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "dashboard_id": {"type": "string", "minLength": 1, "maxLength": 64},
                "widget_id": {"type": "string", "maxLength": 64, "description": "Only to change an existing widget"},
                **drafts.WIDGETS_SCHEMA["items"]["properties"],
            },
            "required": ["dashboard_id"],
        },
    },
}

CRON_FIELD = (
    "5 fields, e.g. 30 7 * * 1-5. Only when the user just wants a public data source kept up to date and names no "
    "time, leave it out: the source's own schedule is used"
)
PROPOSE_SCHEDULE = {
    "type": "function",
    "function": {
        "name": "propose_schedule",
        "description": "Propose running a pipeline on a cron schedule. The user must create it; this call does not.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 128, "description": "Default: the pipeline's name"},
                "pipeline": {"type": "string", "maxLength": 128},
                "cron": {"type": "string", "maxLength": 128, "description": CRON_FIELD},
                "timezone": {"type": "string", "maxLength": 64, "description": "IANA name; default UTC"},
                "params": {"type": "object"},
            },
            "required": ["pipeline"],
        },
    },
}
PROPOSE_QUESTION = {
    "type": "function",
    "function": {
        "name": "propose_question_schedule",
        "description": "Propose that you answer a question again and again on a cron schedule, for example every "
        "morning. For asking, not for running a pipeline. The user must confirm it; this call schedules nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "maxLength": 2000, "description": "Complete in itself"},
                "cron": {
                    "type": "string",
                    "maxLength": 128,
                    "description": "5 fields, at most hourly; working days are 1-5, as in 0 7 * * 1-5",
                },
                "timezone": {"type": "string", "maxLength": 64, "description": "Only if the user names one"},
            },
            "required": ["question", "cron"],
        },
    },
}
# Likewise for being told about a metric (ADR-0106), once one is defined.
SAYS_ALERT = re.compile(
    r"\b(alerts?|alarms?|notif\w*|warn\w*|monitor\w*|watch\w*|keep an eye|heads[- ]up|"
    r"(tell|inform|ping|let) (me|us)( know)? (when|whenever|if|once|as soon))\b",
    re.I,
)
# "Tell me when visits fall" can be read as a question about the past. A small model that takes it so shows the numbers
# and forgets the alert, so it is asked once which of the two it was.
TELL_ME = re.compile(
    r"\b(tell|inform|ping|let|notify|alert|warn) (me|us)( know)? (when|whenever|if|once|as soon)\b", re.I
)
ALERT_NOW = (
    "If I asked to be told when this happens from now on, call propose_metric_alert now, with what I said about the "
    "limit. If I asked about the past, repeat your answer."
)
FALLS = re.compile(r"\b(falls?|drops?|declines?|decreases?|sinks?|shrinks?|goes? down)\b", re.I)
RISES = re.compile(r"\b(rises?|grows?|increases?|jumps?|climbs?|goes? up)\b", re.I)
# A small model took "fall by more than 20%" for above 20: an alert that never comes (ADR-0170).
OTHER_WAY = (
    "the user wants to be told of a {asked}, and this alert is for a {got}. For a fall of over 20%, op is below "
    "and threshold is -20; for a rise, op is above and threshold is 20"
)
ALERT_ARGS = {"op", "threshold", "measure", "cron"}
PROPOSE_ALERT = {
    "type": "function",
    "function": {
        "name": "propose_metric_alert",
        "description": "Propose an alert: the platform checks a defined metric on a schedule and shows the user when "
        "it passes a limit. For being told when a number is too high or too low. The user must confirm it.",
        "parameters": {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "maxLength": 63},
                "measure": {
                    "type": "string",
                    "enum": ["value", "change_pct", "unusual"],
                    "description": "The value; its change in % from the period before; or unusual: far from its own "
                    "history, for when the user names no limit. The last two need a period",
                },
                "period": {
                    "type": "string",
                    "enum": list(metric_defs.GRAINS),
                    "description": "The last complete one, such as week for weekly visits; all data if left out",
                },
                "op": {"type": "string", "enum": ["above", "below"]},
                "threshold": {
                    "type": "number",
                    "description": "The limit; -10 with below for a fall of over 10%. Not for unusual",
                },
                "filters": mcp.METRIC_FILTERS,
                "cron": {"type": "string", "maxLength": 128, "description": "When to look; every day at 7 if left out"},
                "timezone": {"type": "string", "maxLength": 64, "description": "Only if the user names one"},
            },
            "required": ["metric"],
        },
    },
}
PROPOSE_MODEL_TESTS = {
    "type": "function",
    "function": {
        "name": "propose_model_tests",
        "description": "Propose data tests for an existing SQL model. A test is {type: not_null|unique, column}, "
        "{type: accepted_values, column, values}, {type: min_rows, min_rows} or {type: expression, expression: SQL "
        "that is true for every good row}. The user must add them; this call adds nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "minLength": 1, "maxLength": 128},
                "model": {"type": "string", "minLength": 1, "maxLength": 63},
                "tests": {"type": "array", "minItems": 1, "maxItems": 20, "items": {"type": "object"}},
            },
            "required": ["project", "model", "tests"],
        },
    },
}
PROPOSE_TABLE_DOCS = {
    "type": "function",
    "function": {
        "name": "propose_table_docs",
        "description": "Propose a table description (comment), column descriptions, or both. The user must save them; "
        "this call saves nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "minLength": 1, "maxLength": 128},
                "table": {"type": "string", "minLength": 1, "maxLength": 128},
                "comment": {"type": "string", "maxLength": 1000},
                "columns": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "maxLength": 500},
                    "description": "Column name to description",
                },
            },
            "required": ["namespace", "table"],
        },
    },
}
# Offered when the user speaks of metrics, so that every other conversation keeps its shorter prompt (ADR-0096).
SAYS_METRIC = re.compile(r"\b(metrics?|kpis?|goals?|targets?)\b", re.I)
_METRIC = mcp.TOOLS["request_metric"].input_schema
PROPOSE_METRIC = {
    "type": "function",
    "function": {
        "name": "propose_metric",
        "description": "Propose a metric: one aggregate over one table that people then ask for by name. To change a "
        "metric, give its name and only what changes. The user must save it; this call saves nothing.",
        "parameters": {
            "type": "object",
            "properties": {k: v for k, v in _METRIC["properties"].items() if k != "reason"},
            "required": ["name"],
        },
    },
}
# Likewise for work on the text in each row (ADR-0098).
SAYS_TEXT = re.compile(
    r"\b(label|tag|classif\w*|categori[sz]\w*|sentiment|extract\w*|summar(?:i[sz]\w*|y|ies)|translat\w*)(s|led|ling|ged|ging)?\b",
    re.I,
)
PROPOSE_AI_COLUMNS = {
    "type": "function",
    "function": {
        "name": "propose_ai_columns",
        "description": "Propose that a model reads the text in each row of a table and writes the result to a new "
        "table. task classify chooses one of the labels in options, extract finds the values named in options, write "
        "writes a short text as instruction says. The user must start it; this call reads nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "table": {"type": "string", "maxLength": 200, "description": "namespace.table with the text"},
                "key": {"type": "string", "maxLength": 128, "description": "Column that identifies a row"},
                "read_columns": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string"}},
                "task": {"type": "string", "enum": ["classify", "extract", "write"]},
                "options": {"type": "array", "maxItems": 50, "items": {"type": "string"}},
                "instruction": {"type": "string", "maxLength": 2000, "description": "What each option means"},
                "output": {"type": "string", "maxLength": 200, "description": "New table, default <table>_ai"},
            },
            "required": ["table", "key", "read_columns", "task"],
        },
    },
}
# Likewise for a model that predicts something for each row (ADR-0174).
SAYS_TRAIN = re.compile(
    r"\b(train(s|ed|ing)?|machine learning|ml|classifier|predict\w*|probabilit\w*|likelihood|likely to|"
    r"risk (score|model)|churn|(which|who|whether|what) [^.?!]{0,60}\bwill)\b",
    re.I,
)
# And for what a model that was trained says about one case (ADR-0180).
SAYS_CASE = re.compile(
    r"\b(models?|predict\w*|chances?|odds|risks?|risky|riskier|safer?|likel\w+|probab\w+|would|will|estimat\w*|expect\w*|"
    r"scor(e|es|ed|ing)|what if|how good|still (good|works?|right))\b",
    re.I,
)
MODEL_TOOLS = {"list_trained_models", "ask_model"}
PROPOSE_TRAINING = {
    "type": "function",
    "function": {
        "name": "propose_training",
        "description": "Propose to train a machine learning model that predicts one column of a table for each row, a "
        "number, a yes/no column or a text with a few different values. The columns to learn from are chosen for you, "
        "without those that tell the answer. "
        "The user must start it; this call trains nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "table": {"type": "string", "maxLength": 200, "description": "namespace.table with past rows"},
                "target": {
                    "type": "string",
                    "maxLength": 128,
                    "description": "Column with the answer, such as is_late",
                },
                "where": {
                    "type": "string",
                    "maxLength": 1000,
                    "description": "Rows to learn from, if not all, such as is_paid_out AND approved_on < '2020-01-01'",
                },
                "leave_out": {
                    "type": "array",
                    "maxItems": 60,
                    "items": {"type": "string"},
                    "description": "Columns that the descriptions say are filled in after the answer is known",
                },
                "time_column": {
                    "type": "string",
                    "maxLength": 128,
                    "description": "If the table has several dates",
                },
                "model_name": {"type": "string", "maxLength": 48},
                "model_family": {
                    "type": "string",
                    "enum": list(train_plan.FAMILIES),
                    "description": "Only if the user asks for one; else all are tried. tabicl is an open foundation "
                    "model for tables, good with few rows",
                },
                "reason": {"type": "string", "maxLength": 200},
            },
            "required": ["table", "target"],
        },
    },
}
# Likewise for files that were uploaded (ADR-0102).
SAYS_FILE = re.compile(
    r"\b(files?|documents|(this|that|the|a|my|our) document|pdfs?|csvs?|jsonl?|parquet|docx|folders?|landing|upload\w*|"
    r"import\w*|ingest\w*)\b",
    re.I,
)
FILE_TOOLS = {"list_files"}
# And for where a value comes from (ADR-0095).
SAYS_ORIGIN = re.compile(
    # Not where people or goods come from: another tool in the prompt makes a local model read all of it again.
    r"\b(lineage|(columns?|values?|numbers?|figures?|fields?|data|tables?|metrics?|totals?|amounts?|[a-z]+_[a-z_]+|"
    r"it|this|that)\b[^.?!]{0,60}\b(com(e|es|ing)|came) from|origins? of (the |this |that |a )?"
    r"(columns?|values?|numbers?|figures?|fields?|data|tables?|metrics?)|deriv\w*|computed|calculated|upstream|"
    r"downstream|trac(e|es|ed|ing)|fe(d|ed|eds) (by|from|into)|goes into)\b",
    re.I,
)
ORIGIN_TOOLS = {"column_lineage"}
# And for why a metric changed (ADR-0104).
SAYS_WHY = re.compile(
    r"\b(why|explain\w*|reasons?|caus(e|es|ed|ing)|driv(e|es|er|ers|ing|en)|drove|behind|due to|account(s|ed)? for|"
    r"contribut\w*|what (changed|happened|moved|made)|dropp?(ed|ing)?|fell|declin\w*|decreas\w*|increas\w*|grew|"
    r"r[io]se|jump\w*|chang(e|ed|es)|(go|goes|went|gone|going) (up|down)|(lower|higher|fewer|more|less)( \w+)? than)\b",
    re.I,
)
CHANGE_TOOLS = {"explain_metric_change"}
# And for how the numbers are doing in general (ADR-0108).
SAYS_REVIEW = re.compile(
    r"\b(unusual\w*|anomal\w*|abnormal\w*|out of the ordinary|odd|strange|stands? out|metrics|kpis|numbers|"
    r"overview|summar\w*|recap|digest|report|review|how (are|is|did) (we|things|business|it|everything)|"
    r"goals?|targets?|on track|anything (wrong|new|special|interesting))\b",
    re.I,
)
REVIEW_TOOLS = {"review_metrics"}
# And for what comes next (ADR-0109).
SAYS_NEWS = re.compile(
    r"\b(news|what('s| is| has| are)? (new|happen\w*|changed|going on)|(anything|something|everything) (new|special|"
    r"interesting|unusual|changed?|happen\w*)|highlights?|briefing|stands? out|unusual\w*|catch me up|"
    r"bring me up to date)\b",
    re.I,
)
NEWS_TOOLS = {"whats_new"}
SAYS_NEXT = re.compile(
    r"\b(forecast\w*|predict\w*|project(ed|ion|ions)|expect\w*|estimat\w*|outlook|will|going to|likely|probabl[ey]|"
    r"next (few |\d+ )?(days?|weeks?|months?|quarters?)|coming|upcoming|(by|at) the end of|on track|future|tomorrow)\b",
    re.I,
)
NEXT_TOOLS = {"forecast_metric"}
SERIES_TOOLS = {"forecast_series"}  # of a table, also without any metric (ADR-0165)
PROPOSE_LOAD_FILES = {
    "type": "function",
    "function": {
        "name": "propose_load_files",
        "description": "Propose loading uploaded files into a Bronze table: CSV, JSON and Parquet as rows, documents "
        "such as PDF as one row per passage. The user must start it; this call loads nothing.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "maxLength": 500,
                    "description": "From list_files: one file, a folder for all its files, or a pattern such as "
                    "landing/sales/2026-*.csv",
                },
                "table": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Only if the user named one: brz_<area>.<table>. Else it is named after the file",
                },
                "mode": {
                    "type": "string",
                    "enum": ["append", "replace"],
                    "description": "replace only if the user wants the rows that are there now gone",
                },
                "new_files_too": {
                    "type": "boolean",
                    "description": "true only if the user also wants files loaded that are uploaded there later",
                },
            },
            "required": ["path"],
        },
    },
}
# Changes only an engineer may make: tool -> (proposal kind, its check, what the model is told)
ENGINEER_DRAFTS: dict[str, tuple[str, Callable[[Principal, dict[str, Any]], dict[str, Any]], str]] = {
    "propose_model": (
        "model",
        drafts.check_model,
        "Proposed. The model is created only if the user confirms it; the project's next build builds it.",
    ),
    "propose_model_edit": (
        "model_edit",
        drafts.check_model_edit,
        "Proposed. The model changes only if the user applies the edit.",
    ),
    "propose_notebook": (
        "notebook",
        notebook_draft.check,
        "Proposed. The notebook is created only if the user confirms it.",
    ),
    "propose_schedule": (
        "schedule",
        drafts.check_schedule,
        "Proposed. The schedule is created only if the user confirms it.",
    ),
    "propose_model_tests": (
        "model_tests",
        drafts.check_model_tests,
        "Proposed. The tests are added only if the user confirms them.",
    ),
    "propose_ai_columns": (
        "pipeline_run",
        drafts.check_ai_columns,
        "Proposed. The model reads the rows only if the user starts the run.",
    ),
    "propose_metric": (
        "metric",
        drafts.check_metric,
        "Proposed. The metric is saved only if the user confirms it.",
    ),
    "propose_table_docs": (
        "table_docs",
        drafts.draft_table_docs,
        "Proposed. The descriptions are saved only if the user confirms them.",
    ),
}


@dataclass
class Turn:
    answer: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    model: str | None = None
    provider: str | None = None
    rows_seen: bool = False
    source_footer: str = ""  # provenance appended by the workspace, distinct from claims made by the model
    passages: list[tuple[str, str]] = field(default_factory=list)  # text and source of the passages that were read
    unverified: list[str] = field(default_factory=list)  # numbers in the answer that were not looked up (ADR-0067)

    # Queries whose result does not answer the question, with the reason, and the reason of the last one (ADR-0221)
    doubts: dict[str, str] = field(default_factory=dict)
    doubt: str = ""
    result: tuple[str, dict[str, Any]] | None = None  # the last query that worked, and its rows (ADR-0252)
    second: tuple[str, str] | None = None  # the figure of a second list that was asked for, and its query (ADR-0236)
    no_count: dict[str, Any] = field(default_factory=dict)  # a metric that does not say how many there are (ADR-0234)
    missing: list[str] = field(default_factory=list)  # pipelines that would load what was searched for (ADR-0124)
    checked: list[dict[str, str]] = field(default_factory=list)  # checked queries that were run as they are (ADR-0113)

    def out(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "steps": self.steps,
            "proposals": self.proposals,
            "model": self.model,
            "provider": self.provider,
            "unverified": self.unverified,
            "checked": self.checked,
            "executes": False,
        }


def memories_of(user_id: str) -> list[str]:
    """The user's saved notes, oldest first (ADR-0057)."""
    from sqlalchemy import select

    from .db import AgentMemory, session_scope

    with session_scope() as db:
        q = select(AgentMemory.note).where(AgentMemory.user_id == user_id).order_by(AgentMemory.created_at)
        return list(db.scalars(q.limit(MAX_MEMORIES)).all())


# For coding agents that work on files (ADR-0090). The assistant has list_models, get_dashboard and its proposals.
# The checked queries that fit a question are in its instructions (ADR-0113).
NOT_OFFERED = {"get_project_files", "find_checked_queries"}
# Offered once a metric exists (ADR-0096), so that a workspace without any keeps its shorter prompt.
METRIC_TOOLS = {"list_metrics", "query_metric"}
METRICS_HEADER = """
This workspace defined these metrics. When a question asks for one of them, also under another name, call query_metric
with it instead of writing SQL, and name the metric in your answer. A metric only answers what it measures. For anything
else, also about the same table, such as a count of rows when the metric adds up amounts, call run_sql right away.
{metrics}
"""
REVIEW_HEADER = """\
When asked how the numbers or metrics are doing in general, whether anything is unusual, or whether a goal will be
reached, call review_metrics once. Start with the unusual ones, and give their values with what is usual for them. For
a goal, say what it is, how much there is so far, and what is expected at the end.
"""
NEWS_HEADER = """
When asked what is new, what happened or what stands out in the data, call whats_new once, with a topic if the user
named one. Tell the most unusual ones first, each with its value, its month or day, and what makes it stand out, in the
words of the summary. Do not say why it happened: the data does not tell. It only has a few chosen numbers: for a
ranking, such as which country has the highest, for a comparison or for a forecast, query the tables instead.
"""
NEXT_HEADER = """\
When asked what a metric will be, call forecast_metric once. Give the value for the period that was asked about with its
range, and say how far off such forecasts were. It is an estimate from the past, so do not promise it.
"""
SERIES_HEADER = """\
When asked what a value of a table will be, such as an interest rate or a price, first look if a table holds forecasts
by an institution, and prefer them. Else find the table and its columns, then call forecast_series once with a SELECT of
the date and the value of one country or item, for all of the past. Give the value for the period that was asked about
with its range, and say how far off such forecasts were. It is an estimate from the past, and no advice.
"""
MODELS_HEADER = """
These machine learning models were trained here:
{models}
When asked if a model is still good, tell its last check from list_trained_models. If there is none, say so: the
pipeline check_model does it.
"""
ASK_HEADER = """\
When the user asks what one of them would say about a case, such as how likely one loan is to fail, call ask_model once.
Give in case only what the user said, by the names of the inputs, and leave out the rest. Then tell the answer with what
is usual, what moved it most, what was not known, and how good the model is. It says what went with the answer in the
past, not what causes it. For what already happened, query the tables.
"""
CHANGE_HEADER = """\
When asked why a metric went up or down, or what changed in it, call explain_metric_change once. Say how much it
changed, and name the groups that made the difference with their numbers. They say where it changed, not what caused
it, so do not make up a cause.
"""


CHECKED_HEADER = """
An engineer checked these queries for questions like this one. If the user asks the same, call run_sql with the query
exactly as it is, and answer from its result. If they ask for another period, group or filter, change only that and keep
its other conditions: they say which rows count. If the question is about something else, ignore them.
{queries}
"""
SEARCH_HEADER = """
The text in the rows of these tables can be searched by meaning with search_rows: {tables}. Use it when the user asks
what the texts say. Answer from the rows it returns, quote them, and give their keys, or the file and page if they have
those. Leave out rows that do not fit.
"""


# Drafts of something new or changed. With their rules they are almost half of the prompt, which a small model without a
# graphics card reads for minutes, and most questions need none of them (ADR-0219).
DRAFT_TOOLS = {*ENGINEER_DRAFTS, "propose_dashboard", "propose_dashboard_widget", "propose_question_schedule"} - {
    "propose_metric",
    "propose_ai_columns",
}
SAYS_DRAFT = re.compile(
    r"\b(dashboards?|widgets?|charts?|plots?|graphs?|notebooks?|models?|schedul\w*|cron|every|hourly|nightly|"
    r"each ((working |week)?day|morning|week|month|hour)|(at|by) \d{1,2}(:\d\d| ?[ap]m)|from now on|automat\w*|"
    r"remind\w*|regularly|(keep|stay)\w* [^.?!]{0,40}up[- ]to[- ]date|creat(e|es|ing)|build|draft\w*|write|writing|"
    r"make (me|a|an|this|it|that|sure)|add(ing)?|edit\w*|modif\w*|rename|replace|remove|leave out|only keep|put back|"
    r"undo|revert\w*|roll back|restore|fix\w*|repair|tests?|document|documentation|descriptions?|describe|"
    r"set (up|that up|this up|it up)|change (the|this|my|our|it)|turn [^.?!]{0,40}into|"
    r"should (also )?(show|have|contain|display))\b",
    re.I,
)
MORE_TOOLS = "drafting_tools"
DRAFTING_TOOLS = {
    "type": "function",
    "function": {
        "name": MORE_TOOLS,
        "description": "Get the tools that draft something for the user: a dashboard, chart, notebook, SQL model, data "
        "test, table description or schedule, new or changed. Not needed to answer a question.",
        "parameters": {"type": "object", "properties": {}},
    },
}


def tool_specs(p: Principal, about: str = "", drafts_too: bool = False) -> list[dict[str, Any]]:
    """The tools for a conversation. ``about`` is what the user said in it. ``drafts_too`` offers the tools for drafts
    whatever the words are."""
    hidden = NOT_OFFERED if metric_defs.names_for_prompt(1) else NOT_OFFERED | METRIC_TOOLS
    if not ai_columns.searchable(1):
        hidden = hidden | {"search_rows"}
    if not SAYS_FILE.search(about):
        hidden = hidden | FILE_TOOLS
    if not SAYS_ORIGIN.search(about):
        hidden = hidden | ORIGIN_TOOLS
    if "query_metric" in hidden or not SAYS_WHY.search(about):
        hidden = hidden | CHANGE_TOOLS
    if "query_metric" in hidden or not SAYS_REVIEW.search(about):
        hidden = hidden | REVIEW_TOOLS
    if "query_metric" in hidden or not SAYS_NEXT.search(about):
        hidden = hidden | NEXT_TOOLS
    if not SAYS_NEXT.search(about):
        hidden = hidden | SERIES_TOOLS
    if not (SAYS_CASE.search(about) and ask_model.known()):
        hidden = hidden | MODEL_TOOLS
    if not SAYS_NEWS.search(about) or not news.loaded():
        hidden = hidden | NEWS_TOOLS
    specs = [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
        for t in mcp.visible_tools(p)
        if t.name not in hidden
    ]
    specs.append(PROPOSE_QUERY)
    specs.append(PROPOSE_MEMORY)
    specs.append(PROPOSE_QUESTION)
    if p.has_role("analyst"):
        if "query_metric" not in hidden and SAYS_ALERT.search(about):
            specs.append(PROPOSE_ALERT)
        specs.append(PROPOSE_DASHBOARD)
        specs.append(PROPOSE_WIDGET)
    if p.has_role("engineer"):
        specs.append(PROPOSE_RUN)
        specs.append(PROPOSE_MODEL)
        specs.append(PROPOSE_MODEL_EDIT)
        specs.append(PROPOSE_NOTEBOOK)
        specs.append(PROPOSE_SCHEDULE)
        specs.append(PROPOSE_MODEL_TESTS)
        specs.append(PROPOSE_TABLE_DOCS)
        if SAYS_METRIC.search(about):
            specs.append(PROPOSE_METRIC)
        if SAYS_TEXT.search(about):
            specs.append(PROPOSE_AI_COLUMNS)
        if SAYS_TRAIN.search(about):
            specs.append(PROPOSE_TRAINING)
        if SAYS_FILE.search(about):
            specs.append(PROPOSE_LOAD_FILES)
    if not (drafts_too or SAYS_DRAFT.search(about)):
        specs = [t for t in specs if t["function"]["name"] not in DRAFT_TOOLS] + [DRAFTING_TOOLS]
    return specs


def _all_tool_names() -> set[str]:
    said = "label metric file lineage why alert numbers train"
    return {MORE_TOOLS, *mcp.TOOLS} | {
        t["function"]["name"] for t in tool_specs(Principal("", "", "admin"), said, drafts_too=True)
    }


def _args(call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    fn = call.get("function") or {}
    raw = fn.get("arguments") or "{}"
    try:
        args = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError):
        args = {}
    return str(fn.get("name") or ""), args if isinstance(args, dict) else {}


def _other_way(question: str, args: dict[str, Any]) -> str | None:
    """What is wrong with an alert for a change in the other direction than the user speaks of."""
    falls = bool(FALLS.search(question))
    if args.get("measure") != "change_pct" or falls == bool(RISES.search(question)):
        return None  # not about a change, or the question names both directions or none
    if args.get("op") != ("above" if falls else "below"):
        return None
    return OTHER_WAY.format(asked="fall" if falls else "rise", got="rise" if falls else "fall")


def _propose(p: Principal, name: str, args: dict[str, Any], turn: Turn) -> str:
    if name == "propose_query":
        ok = "Proposed. The user can open it in the SQL editor."
        again = {"tool": name, "arguments": args, "ok": False} in turn.steps  # it insists on a query without rows
        return _draft(turn, "query", lambda: drafts.check_query(p, args, empty_ok=again), ok)
    if name == "propose_memory":
        note = " ".join(str(args.get("note") or "").split())
        if len(note) < 3:
            return "Error: note is required"
        turn.proposals.append({"kind": "memory", "note": note[:MEMORY_CHARS]})
        return "Proposed. The note is saved only if the user confirms it."
    if name == "propose_question_schedule":
        ok = "Proposed. It is asked on that schedule only if the user confirms it."
        return _draft(turn, "question_schedule", lambda: drafts.check_question(p, args), ok)
    if name == "propose_metric_alert" and p.has_role("analyst"):
        ok = "Proposed. The alert is set only if the user confirms it."
        text = _draft(turn, "metric_alert", lambda: drafts.check_alert(p, args), ok)
        if text == ok and (now := turn.proposals[-1])["compared"] is not None:
            pct = now["alert"]["measure"] == "change_pct"
            text += f" Now it is {now['compared']:.1f}%" if pct else f" Now it is {now['value']:g}"
            if usual := now["usual"]:
                text += f", and usually from {usual['low']:g} to {usual['high']:g}"
            text += ", past the limit, so it would show at once: tell the user." if now["reached"] else "."
        return text
    if name == "propose_pipeline_run" and p.has_role("engineer"):
        pipeline = str(args.get("pipeline") or "")
        known = {x["name"] for x in mcp.call_tool(p, {"name": "list_pipelines"})["structuredContent"]["pipelines"]}
        if pipeline not in known:
            return f"Error: unknown pipeline {pipeline!r}; call list_pipelines"
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        try:
            actions.check_params(pipeline, params)
        except ValueError as e:
            return f"Error: {e}. list_pipelines shows the parameters of each pipeline"
        reason = str(args.get("reason") or "")[:300]
        turn.proposals.append({"kind": "pipeline_run", "pipeline": pipeline, "params": params, "reason": reason})
        return "Proposed. The run starts only if the user approves it."
    if name == "propose_load_files" and p.has_role("engineer"):
        try:
            found = load_files.check(p, args)
            turn.proposals.extend(x for x in found if x not in turn.proposals)
        except ValueError as e:
            return f"Error: {e}"
        return "Proposed. Nothing is loaded until the user starts the run, or creates the schedule for new files."
    if name == "propose_training" and p.has_role("engineer"):
        ok = "Proposed. The model is trained only if the user starts the run."
        text = _draft(turn, "pipeline_run", lambda: train_plan.plan(p, args), ok)
        return f"{ok} {turn.proposals[-1]['reason']}" if text == ok else text
    if name in ENGINEER_DRAFTS and p.has_role("engineer"):
        kind, check, ok = ENGINEER_DRAFTS[name]
        return _draft(turn, kind, lambda: check(p, args), ok)
    if name == "propose_dashboard" and p.has_role("analyst"):
        return _draft(
            turn,
            "dashboard",
            lambda: drafts.check_dashboard(p, args),
            "Proposed. The dashboard is created only if the user confirms it.",
        )
    if name == "propose_dashboard_widget" and p.has_role("analyst"):
        return _draft(
            turn,
            "widget",
            lambda: drafts.check_dashboard_widget(p, args),
            "Proposed. The dashboard changes only if the user applies it. A draft that keeps nothing of the widget it "
            "names is proposed as a new widget, and the old one stays.",
        )
    return f"Error: unknown tool {name!r}"


def _draft(turn: Turn, kind: str, check: Callable[[], dict[str, Any]], ok: str) -> str:
    """Propose a draft that passes its check (drafts.py), or tell the model what to fix."""
    try:
        draft = {"kind": kind, **check()}
    except ValueError as e:
        return f"Error: {e}"
    if kind in NAMED:  # Some models draft a thing again to change it: the user gets the last one (ADR-0246).
        same = _named(draft)
        turn.proposals = [x for x in turn.proposals if x["kind"] != kind or _named(x) != same]
    turn.proposals.append(draft)
    return ok


# Proposals of a thing with a name, of which there can be only one.
NAMED = ("dashboard", "notebook", "model", "metric")


def _named(draft: dict[str, Any]) -> tuple[str, str]:
    about = draft["metric"] if draft["kind"] == "metric" else draft
    return str(about.get("project") or ""), str(about.get("name") or "").strip().lower()


def _no_values(result: dict[str, Any]) -> bool:
    return all(v is None for row in result.get("rows") or [] for v in row)


NO_COLUMN = re.compile(r'column "([^"]+)" not found|does not have a column named "([^"]+)"', re.I)


TOO_LARGE = re.compile(r"cast(ing)? value .* to (type )?DECIMAL", re.I)
ALIASED = re.compile(r'Referenced table "([^"]+)" not found')
SQL_BLOCK = re.compile(r"```sql\s*\n(.*?)```", re.I | re.S)
MAX_ANSWER_QUERIES = 3


def _queries_in_answer(p: Principal, text: str, turn: Turn, said: list[str]) -> None:
    """Small models often write the query into the answer instead of calling propose_query. The user gets the same card
    for it (ADR-0077), if the engine accepts the query and it is not one from the conversation."""
    if turn.proposals:
        return
    known = {" ".join(x.split()) for x in said}
    for sql in SQL_BLOCK.findall(text)[:MAX_ANSWER_QUERIES]:
        plain = " ".join(sql.strip().rstrip(";").split())
        if any(plain in x for x in known):
            continue
        try:
            draft = drafts.check_query(p, {"title": "Query from the answer", "sql": sql}, empty_ok=True)
        except ValueError:
            continue
        turn.proposals.append({"kind": "query", **draft})


def _with_catalog(sql: str) -> str:
    """The query with ``lakehouse.`` before each table that is written as ``schema.table`` (ADR-0148). There is no other
    catalog, and small models leave the word out and then repeat the query that failed. The rest stays as written."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return sql
    tables = list(tree.find_all(exp.Table))
    known = {"lakehouse", "information_schema", "pg_catalog", "main", *(t.alias_or_name.lower() for t in tables)}
    starts = {
        t.args["db"].meta.get("start") for t in tables if t.db and not t.catalog and t.db.lower() not in known
    } - {None}
    for at in sorted(starts, reverse=True):
        sql = f"{sql[:at]}lakehouse.{sql[at:]}"
    return sql


def _with_alias(sql: str, table: str) -> str | None:
    """The query with ``table.column`` written as ``alias.column``, when the table is there once and has an alias."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return None
    found = [t for t in tree.find_all(exp.Table) if t.name.lower() == table.lower()]
    if len(found) != 1 or not found[0].alias:
        return None
    for c in tree.find_all(exp.Column):
        if c.table.lower() == table.lower():
            c.replace(exp.column(c.this.copy(), table=found[0].alias))
    return tree.sql(dialect="duckdb")


def _from_the_right_table(p: Principal, sql: str, column: str) -> str | None:
    """The query with a column taken from the one of its tables that has it (ADR-0141). None when no table or several
    have it, or when the column is not written with its table."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb") if column else None
    except sqlglot.errors.SqlglotError:
        return None
    if tree is None or len(list(tree.find_all(exp.Select))) != 1:
        return None
    has: dict[str, set[str]] = {}
    for t in tree.find_all(exp.Table):
        about = mcp.call_tool(p, {"name": "describe_table", "arguments": {"namespace": t.db, "table": t.name}})
        if about["isError"]:
            return None
        has[t.alias_or_name.lower()] = {c["name"].lower() for c in about["structuredContent"]["schema"]}
    right = [alias for alias, columns in has.items() if column.lower() in columns]
    wrong = [
        c
        for c in tree.find_all(exp.Column)
        if c.name.lower() == column.lower() and c.table and column.lower() not in has.get(c.table.lower(), {column})
    ]
    if len(right) != 1 or not wrong:
        return None
    for c in wrong:
        c.set("table", exp.to_identifier(right[0]))
    return tree.sql(dialect="duckdb")


def _without_decimals(sql: str) -> str | None:
    """The same query with DOUBLE where it casts to a DECIMAL, which is too small for large numbers (ADR-0136)."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return None
    casts = [c for c in tree.find_all(exp.Cast) if c.to.is_type("decimal")]
    for c in casts:
        c.set("to", exp.DataType.build("double"))
    return tree.sql(dialect="duckdb") if casts else None


def _one_row(result: dict[str, Any]) -> str:
    """A single row in words: small models otherwise read ``row_count`` as the answer to "how many" (ADR-0078)."""
    rows, columns = result.get("rows") or [], result.get("columns") or []
    if len(rows) != 1 or not 1 <= len(columns) <= 6:
        return ""
    return "\nThe result: " + ", ".join(f"{c['name']} = {v}" for c, v in zip(columns, rows[0], strict=False)) + "."


def _tables_with(p: Principal, column: str) -> list[str]:
    if not 1 <= len(column) <= 100:
        return []
    res = mcp.call_tool(p, {"name": "search_catalog", "arguments": {"query": column}})
    if res["isError"]:
        return []
    return [
        f"lakehouse.{h['namespace']}.{h['table']}"
        for h in res["structuredContent"]["hits"]
        if h.get("kind") == "column" and h["column"].lower() == column.lower()
    ]


COLUMNS_OF = 3  # the best tables of a search come with their columns, and with the tables they join to
MOST_TABLES = 7
MOST_COLUMNS = 40


# "Per inhabitant" is a division by the population, which another table has (ADR-0138).
PER_PERSON = re.compile(r"\b(?:per|for each|for every|each|by) (?:person|inhabitant|head|capita|citizen)\b", re.I)


def _with_columns(p: Principal, found: list[dict[str, Any]], question: str = "") -> str:
    """The columns and joins of the first tables that a search found (ADR-0138). Small models otherwise need a step for
    each table, and stop before they have the one that completes the answer. Read as the user; no descriptions."""
    wanted = [(t["namespace"], t["table"]) for t in found[:COLUMNS_OF]]
    lines, joined, more, people = [], [], [], ""
    if PER_PERSON.search(question):
        for name in _tables_with(p, "population")[:1]:
            people = f"\nFor a value per person, divide it by the column population of {name}, "
            people += "of the same year, in the query itself. One tonne is 1000 kg."
            ns, table = name.removeprefix("lakehouse.").split(".", 1)
            if (ns, table) not in wanted:
                wanted.insert(1, (ns, table))
    for ns, table in wanted:  # grows: a table brings the dimensions that it joins to
        res = mcp.call_tool(p, {"name": "describe_table", "arguments": {"namespace": ns, "table": table}})
        if res["isError"]:
            continue
        about = res["structuredContent"]
        columns = [f"{c['name']} {c['type']}" for c in about["schema"]]
        left_out = ["..."] if len(columns) > MOST_COLUMNS else []
        lines.append(f"- lakehouse.{ns}.{table}({', '.join([*columns[:MOST_COLUMNS], *left_out])})")
        for j in about.get("joins") or []:
            here, there = f"{ns}.{table}.{j['column']}", f"{j['table']}.{j['table_column']}"
            other = tuple(j["table"].split(".", 1))
            if other not in wanted and (j["matches"] == "many" or len(wanted) >= MOST_TABLES):
                more.append(j["table"])
                continue
            if other not in wanted:
                wanted.append(other)
            if j["matches"] == "one":
                joined.append(f"- {here} = {there}")
    if not lines:
        return ""
    known = {".".join(w) for w in wanted}
    text = "\nColumns of the best tables, so you need no describe_table for them:\n" + "\n".join(lines)
    if joined:
        text += "\nThey join on:\n" + "\n".join(joined)
    if rest := [t for t in dict.fromkeys(more) if t not in known]:
        text += f"\nMore tables that join to these: {', '.join(rest[:8])}."
    return text + people


def _usage_note(p: Principal, args: dict[str, Any], result: dict[str, Any]) -> str:
    """What a list of uses does not say by itself (ADR-0082): people act on "nothing uses it" by dropping something."""
    if not result.get("exists", True):
        name = str(args.get("table") or "")
        found = _tables_with(p, name)
        if found:
            return (
                f"\nThere is no such table, but {name} is a column of {', '.join(found[:10])}. If the user means the "
                f"column, call table_usage for the table they name, with column={name}."
            )
        return "\nThere is no such table. Find its namespace and name with find_tables, then call table_usage again."
    if not result.get("used_by"):
        what = f"column {args['column']} of {result['table']}" if args.get("column") else f"table {result['table']}"
        return (
            f"\nThis is about the {what} only. Nothing in OpenLakehouse is known to use it. Notebooks and tools "
            "outside are not tracked, so do not call it safe to drop."
        )
    return ""


def _asked_group(p: Principal, question: str, sql: str) -> str:
    """The user asked for something per country, and the query groups by something else (ADR-0083). Only said when a
    table has a column of that name; one catalog search at most for each word."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    if not tree.args.get("group"):
        return ""
    used = set(re.findall(r"[a-z0-9]+", sql.lower().replace("_", " ")))
    for m in PER.finditer(question):
        for word in (w.lower() for w in m.groups() if w):
            if used & {word, word + "s", word.removesuffix("s")}:
                continue
            if found := _tables_with(p, word):
                return (
                    f"the user asked for it per {word}, and this query does not use that column. It is in "
                    f"{', '.join(found[:10])}: join that table and group by {word}"
                )
    return ""


def _written_otherwise(p: Principal, sql: str) -> list[str]:
    """The texts that a query asks for and that its tables write in another way, such as wheat for Wheat (ADR-0136).
    Looked up as the user, for three filters at most."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return []
    tables = {t.alias_or_name.lower(): t for t in tree.find_all(exp.Table) if t.db}
    asked: list[tuple[exp.Column, str]] = []
    for f in tree.find_all(exp.EQ, exp.In, exp.Like):
        texts = f.expressions if isinstance(f, exp.In) else [f.expression]
        if isinstance(f.this, exp.Column):
            asked += [(f.this, x.this.strip("%")) for x in texts if isinstance(x, exp.Literal) and x.is_string]
    out = []
    for column, text in asked[:3]:
        table = tables.get(column.table.lower()) if column.table else None
        if table is None and len(tables) == 1:
            table = next(iter(tables.values()))
        if table is None or not text:
            continue
        name = exp.table_(table.name, db=table.db, catalog=table.catalog or "lakehouse", quoted=True).sql("duckdb")
        col, lit = exp.column(column.name, quoted=True).sql("duckdb"), exp.Literal.string(text.lower()).sql("duckdb")
        like = f"SELECT {col} AS v FROM {name} WHERE contains(lower(CAST({col} AS VARCHAR)), {lit}) GROUP BY 1"
        like += f" ORDER BY length(CAST({col} AS VARCHAR)), 1 LIMIT 6"  # the nearest first
        res = mcp.call_tool(p, {"name": "run_sql", "arguments": {"sql": like, "limit": 6}})
        values = [] if res["isError"] else [str(r[0]) for r in res["structuredContent"]["rows"]]
        same = text.lower() in {v.lower() for v in values}
        if values and not same and (whole := _in_another_column(p, table, column.name, text, whole=True)):
            # What another column has as it is comes before what this one has in part (ADR-0223).
            out.append(whole)
        elif values and not {t for c, t in asked if c == column} & set(values):
            out.append(f"{column.sql('duckdb')} has {', '.join(map(repr, sorted(values)))}, and not {text!r}")
        elif not values and (codes := _codes_for(p, table, column.name, text)):
            out.append(f"{column.sql('duckdb')} holds codes: {', '.join(codes)}")
        elif not values and (other := _in_another_column(p, table, column.name, text)):
            out.append(other)
    return out


def _columns(p: Principal, namespace: str, table: str) -> list[dict[str, Any]]:
    about = mcp.call_tool(p, {"name": "describe_table", "arguments": {"namespace": namespace, "table": table}})
    return [] if about["isError"] else about["structuredContent"]["schema"]


def _about(p: Principal, namespace: str, table: str) -> dict[str, Any]:
    res = mcp.call_tool(p, {"name": "describe_table", "arguments": {"namespace": namespace, "table": table}})
    return {} if res["isError"] else res["structuredContent"]


def _rows_of(p: Principal, sql: str) -> list[list[Any]]:
    res = mcp.call_tool(p, {"name": "run_sql", "arguments": {"sql": sql}})
    return [] if res["isError"] else [list(row) for row in res["structuredContent"]["rows"]]


def _in_another_column(p: Principal, table: exp.Table, column: str, text: str, whole: bool = False) -> str:
    """The text is in another column of the same table (ADR-0151): 10-Year is a term, and no key of a security.
    ``whole``: only where it is all of the value."""
    others = [
        exp.column(c["name"], quoted=True).sql("duckdb")
        for c in _columns(p, table.db, table.name)
        if str(c["type"]).lower() in ("string", "varchar") and c["name"].lower() != column.lower()
    ][:12]
    if len(text) < 3 or not others:
        return ""
    name = exp.table_(table.name, db=table.db, catalog=table.catalog or "lakehouse", quoted=True).sql("duckdb")
    lit = exp.Literal.string(text.lower()).sql("duckdb")
    found = [
        f"min({c}) FILTER ({f'lower({c}) = {lit}' if whole else f'contains(lower({c}), {lit})'}) AS {c}" for c in others
    ]
    res = mcp.call_tool(p, {"name": "run_sql", "arguments": {"sql": f"SELECT {', '.join(found)} FROM {name}"}})
    if res["isError"] or not res["structuredContent"]["rows"]:
        return ""
    hits = [f"{c} = {v!r}" for c, v in zip(others, res["structuredContent"]["rows"][0], strict=False) if v]
    return f"{column} has no {text!r}, but the same table has {' and '.join(hits[:3])}" if hits else ""


def _codes_for(p: Principal, table: exp.Table, column: str, text: str) -> list[str]:
    """What a code stands for is in the dimension that the column leads to (ADR-0141): someone who filters the product
    code on wheat means the code of the product with that name."""
    args = {"namespace": table.db, "table": table.name}
    about = mcp.call_tool(p, {"name": "describe_table", "arguments": args})
    to = [] if about["isError"] else about["structuredContent"].get("joins") or []
    to = [j for j in to if j["column"].lower() == column.lower() and j["matches"] == "one"]
    if not to:
        return []
    ns, dim = to[0]["table"].split(".", 1)
    about = mcp.call_tool(p, {"name": "describe_table", "arguments": {"namespace": ns, "table": dim}})
    names = [] if about["isError"] else [c["name"] for c in about["structuredContent"]["schema"]]
    key, lit = (
        exp.column(to[0]["table_column"], quoted=True).sql("duckdb"),
        exp.Literal.string(text.lower()).sql("duckdb"),
    )
    for name in [c for c in names if c.lower().endswith("name")][:2]:
        col = exp.column(name, quoted=True).sql("duckdb")
        source = exp.table_(dim, db=ns, catalog="lakehouse", quoted=True).sql("duckdb")
        # The shortest name first: Wheat before Wheat flour.
        find = (
            f"SELECT {key}, {col} FROM {source} WHERE contains(lower({col}), {lit}) ORDER BY length({col}), 1 LIMIT 3"
        )
        res = mcp.call_tool(p, {"name": "run_sql", "arguments": {"sql": find, "limit": 3}})
        if not res["isError"] and (rows := res["structuredContent"]["rows"]):
            return [f"{code!r} is {label!r} in {dim}.{name}" for code, label in rows]
    return []


def _nothing_matched(p: Principal, sql: str, question: str = "") -> str:
    """What to say about a query without values. A filter on text may look in the wrong table (ADR-0083): the customer
    is not called Sweden, but another table says who lives there."""
    done = "Tell the user that there is no such data."
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        tree = None
    if other := asked.as_flag(question, sql, lambda ns, table: _columns(p, ns, table), lambda q: _rows_of(p, q)):
        return f"\nThis result holds no values: {other}. Correct the query and run it again."
    if other := _written_otherwise(p, sql):
        return f"\nThis result holds no values: {'; '.join(other)}. Correct the query and run it again."
    if never := asked.beyond(question, sql, lambda q: _rows_of(p, q)):
        then = "Run that, and say in the answer which time or number it is for"
        if not asked.better(never):
            then = (
                "Correct the query if you chose that condition. If the user asked for it, tell the user that there is "
                "no such data, and what there is"
            )
        return f"\nThis result holds no values: {never}. {then}."
    if tree is not None:
        read = {f"{t.db}.{t.name}".lower() for t in tree.find_all(exp.Table)}
        for f in tree.find_all(exp.EQ, exp.Like, exp.ILike):
            if isinstance(f.expression, exp.Literal) and f.expression.is_string and (c := f.this.find(exp.Column)):
                other = [t for t in _tables_with(p, c.name) if t.removeprefix("lakehouse.").lower() not in read]
                if other:
                    done = (
                        f"{', '.join(other[:10])} also has the column {c.name}. If what the user named could be a "
                        "value there, look at that table and join it. If not, tell the user that there is no such data."
                    )
                break
    return f"\nThis result holds no values: nothing matched. {done}"


def _pipeline_note(p: Principal, query: str) -> str:
    """A table search for the name of a pipeline (ADR-0083): "run daily_orders" is not a question about a table."""

    def plain(s: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", s.lower()))

    res = mcp.call_tool(p, {"name": "list_pipelines", "arguments": {}})
    if res["isError"]:
        return ""
    names = [x["name"] for x in res["structuredContent"]["pipelines"] if plain(x["name"]) == plain(query)]
    if not names:
        return ""
    if p.has_role("engineer"):
        todo = "call propose_pipeline_run"
    else:
        todo = f"say that you cannot start it for a user with the role {p.role} and that an engineer can; show no rows"
    return (
        f"\n{names[0]} is a pipeline, not a table. To say how its runs went, call list_runs with it. "
        f"If the user asked to run or start it, {todo}."
    )


def _not_loaded_note(p: Principal, found: list[dict[str, Any]]) -> str:
    """No table holds what the user asks about, but a pipeline that nobody has run would load it (ADR-0124)."""
    names = " or ".join(x["pipeline"] for x in found)
    if p.has_role("engineer"):
        todo = f"say that it is not loaded yet and call propose_pipeline_run with {names}, without parameters"
    else:
        todo = f"say that it is not loaded yet and that an engineer can load it with the pipeline {names}"
    return (
        f"\nNo table has the data that not_loaded_yet names. If that is what the user asks about, {todo}. "
        "Never answer from another table or from memory instead."
    )


def _missing_now(p: Principal, question: str, text: str, turn: Turn, can_propose: bool) -> str:
    """What to say once to an answer about data that a pipeline would load. Small models give up without a search, or
    name the pipeline and leave the user to find it (ADR-0124). Empty: the answer can stay."""
    if turn.rows_seen or turn.proposals:
        return ""
    if not turn.steps:
        found = mcp.not_loaded(question).get("not_loaded_yet")
        if found:
            turn.missing = [x["pipeline"] for x in found]
            return json.dumps({"not_loaded_yet": found}) + _not_loaded_note(p, found) + " " + OR_REPEAT
    elif can_propose and p.has_role("engineer"):
        named = [name for name in turn.missing if name in text]
        if named:
            return (
                f"Call propose_pipeline_run with {named[0]} now, without parameters: I approve it or not. {OR_REPEAT}"
            )
    return ""


def _not_loaded_yet(p: Principal, text: str, turn: Turn, can_propose: bool) -> str:
    """Told once, some models still give up without a word about the pipeline that has the data. Then we say it, and
    propose the run to those who can start it."""
    if not turn.missing or turn.rows_seen or turn.proposals or any(name in text for name in turn.missing):
        return ""
    if can_propose:
        _propose_run(p, turn.missing[0], turn)
    if turn.proposals:
        return (
            f"\n\nThe pipeline {turn.missing[0]} loads data on this, and nobody has run it yet. I propose to run it. "
            "It starts only if you approve it."
        )
    who = "You can start it" if p.has_role("engineer") else "An engineer can start it"
    return f"\n\nThe pipeline {turn.missing[0]} loads data on this, and nobody has run it yet. {who} under Pipelines."


def _unread(found: str, steps: list[dict[str, Any]], every: bool = False) -> bool:
    """None of the tables that a search puts first was used in a call that worked. ``every``: not all of them were."""
    names = [m[1] for m in re.finditer(r'"table": "(\w+)"', found)][:BEST]
    read = " ".join(json.dumps(x["arguments"]) for x in steps if x["ok"] and x["tool"] not in SEARCHES)
    # After a search alone, the no is about the tables that it found.
    used = [bool(re.search(rf"\b{n}\b", read)) for n in names]
    return bool(names and read) and not (all(used) if every else any(used))


def _propose_run(p: Principal, name: str, turn: Turn) -> None:
    _propose(p, "propose_pipeline_run", {"pipeline": name, "reason": "It loads the data that you asked about."}, turn)


def _propose_load(p: Principal, question: str, text: str, turn: Turn) -> str:
    """Told once, some small models name the pipeline and still do not call the tool. If they did no more than
    search, we propose the run: the user approves it or not, as with any other proposal. Empty: nothing proposed."""
    # Some look at the list of pipelines and runs too. Then only a no counts: the question may be about the runs.
    looked = (*SEARCHES, *LISTS) if DENIES.search(text) else SEARCHES
    if turn.proposals or any(x["tool"] not in looked for x in turn.steps):
        return ""
    name = next((x for x in turn.missing if x in text and x not in question), "")
    if not name:
        return ""
    _propose_run(p, name, turn)
    if not turn.proposals:  # refused, for example because the user is no engineer
        return ""
    return (
        f"The data for this is not loaded yet. The pipeline {name} loads it, and I propose to run it. "
        "It starts only if you approve it. Ask me again when it has finished."
    )


def _distance(p: Principal, sql: str) -> str:
    """distance_km used as if it were a column (ADR-0224), with the coordinates of the two tables of the query."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    places = []
    for t in (t for t in tree.find_all(exp.Table) if t.db):
        if {"latitude", "longitude"} <= {c["name"].lower() for c in _columns(p, t.db, t.name)}:
            places.append(t.alias_or_name)
    a, b = (*places, "a", "b")[:2] if len(places) != 1 else (places[0], "b")
    return (
        "\ndistance_km is a function and not a column. Write "
        f"distance_km({a}.latitude, {a}.longitude, {b}.latitude, {b}.longitude) AS km, and ORDER BY km. "
        "Join the two tables with CROSS JOIN: the nearest place can be in another city, so do not join on its name."
    )


def _query_hint(p: Principal, error: str, sql: str) -> str:
    """What a failed query should do instead. For a column asked for in the wrong place: which tables do have it. Small
    models tend to try the same query again instead of looking. Read through the catalog search, as the caller."""
    if m := ALIASED.search(error):
        if fixed := _with_alias(sql, m.group(1)):
            return f"\nThe table has an alias, and columns need it. Use exactly this query: {fixed}"
        return (
            f"\nIf the FROM clause gives {m.group(1)} an alias, columns need that alias: with FROM {m.group(1)} t, "
            f"write t.column, not {m.group(1)}.column."
        )
    if TOO_LARGE.search(error) and (fixed := _without_decimals(sql)):
        return f"\nThe number is too large for that DECIMAL. Use exactly this query: {fixed}"
    if "returns no rows" in error and (other := _written_otherwise(p, sql)):
        return f"\n{'; '.join(other)}."
    m = NO_COLUMN.search(error)
    column = (m.group(1) or m.group(2)).split(".")[-1] if m else ""
    if column.lower() == "distance_km" and (near := _distance(p, sql)):
        return near
    if fixed := _from_the_right_table(p, sql, column):
        text = f"\nAnother table of your query has the column {column}. Use exactly this query: {fixed}"
        other = _written_otherwise(p, fixed)  # the next mistake, before it costs another step
        return f"{text}\nBut correct this first: {'; '.join(other)}." if other else text
    found = _tables_with(p, column)
    if not found:
        return ""
    return f"\nTables that have a column {column}: {', '.join(found[:10])}. Join one if it holds what you need."


def _insist(p: Principal, question: str, otherwise: str) -> str:
    """What to say to an answer that should have been a proposal. Small models take any way out that they are given,
    so a clear request gets none (ADR-0085). Engineers only: others ask for much that they have no tool for."""
    if not p.has_role("engineer") or not (ASKED.search(question) or ASKED_TO_TRAIN.search(question)):
        return otherwise
    return DO_IT.format(question=" ".join(question.split())[:500])


HOW_MANY = re.compile(r"\b(how many|number of|count)\b", re.I)
# Units in which nothing but money or a share is counted.
NO_COUNT = re.compile(r"^([A-Z]{3}|[$€£¥%]|percent|dollars?|euros?)$")
MONEY = re.compile(r"\b(dollars?|euros?|pounds?|usd|eur|gbp|money|percent)\b", re.I)


def _not_a_count(question: str, result: dict[str, Any]) -> str:
    """The user asked how many there are, and the metric is an amount of money or a share (ADR-0226)."""
    unit = str(result.get("unit") or "")
    if not HOW_MANY.search(question) or MONEY.search(question) or not NO_COUNT.search(unit):
        return ""
    return (
        f"\nThis does not say how many: {result['metric']} is in {unit}. If the user asked for a number of things, "
        "count them with run_sql on the table, without the filters of this metric"
    )


# A request to change something, not to write a query (ADR-0083).
CHANGE = re.compile(
    r"\b(change|update|edit|modify|filter|fix|undo|revert|roll back|put back|rename|remove|add|leave out|only keep)\b",
    re.I,
)


def _not_the_model(p: Principal, question: str, turn: Turn) -> str:
    """The user asked to change a SQL model that was just read, and the model proposes a query (ADR-0083)."""
    if not p.has_role("engineer") or not CHANGE.search(question) or re.search(r"\bquery\b", question, re.I):
        return ""
    asked = set(re.findall(r"\w+", question.lower()))
    for x in turn.steps:
        name = str(x["arguments"].get("model") or "")
        if x["ok"] and x["tool"] in ("list_models", "model_history") and name.lower() in asked:
            return (
                f"a query does not change the SQL model {name}. To change it, call propose_model_edit with its "
                "complete new SQL"
            )
    return ""


def _call(p: Principal, name: str, args: dict[str, Any], turn: Turn, question: str = "") -> tuple[str, bool]:
    if sql := str(args.get("sql") or ""):
        sql = _with_catalog(sql)
        args["sql"] = sql  # in place: the steps show what ran
    if name == "propose_query" and {"tool": name, "arguments": args, "ok": False} not in turn.steps:
        if other := _not_the_model(p, question, turn) or _asked_group(p, question, sql) or mcp.join_note(p, sql):
            return f"Error: {other}. If this is right as it is, propose exactly the same query again", False
    if name == "propose_metric_alert" and {"tool": name, "arguments": args, "ok": False} not in turn.steps:
        if other := _other_way(question, args):
            return f"Error: {other}. If this is right as it is, propose exactly the same alert again", False
    if name.startswith("propose_"):
        text = _propose(p, name, args, turn)
        ok = not text.startswith("Error")
        return text if ok else text + _query_hint(p, text, str(args.get("sql") or "")), ok
    try:
        res = mcp.call_tool(p, {"name": name, "arguments": args})
    except LookupError as e:
        limit = name == "query_metric" and ALERT_ARGS & set(args) and SAYS_ALERT.search(question)
        return f"Error: {e}" + (
            "\nA limit belongs to an alert: call propose_metric_alert with it." if limit else ""
        ), False
    if not res["isError"] and name in ROW_TOOLS:
        turn.rows_seen = True
    text = res["content"][0]["text"]
    if not res["isError"] and name in ROW_TOOLS:
        text = json.dumps(shorter(res["structuredContent"]))
    if not res["isError"] and name == "run_sql":
        turn.result = sql, res["structuredContent"]
    if res["isError"] and name == "run_sql":
        text += _query_hint(p, text, str(args.get("sql") or ""))
        if wrong := mcp.join_note(p, sql):
            text += f"\n{wrong}."
    if not res["isError"] and name == "run_sql" and (wrong := res["structuredContent"].get("note")):
        text += f"\nDo not use this result. {wrong}."  # it is in the JSON too, but small models read the end (ADR-0134)
        if _no_values(res["structuredContent"]) and (other := _written_otherwise(p, sql)):
            text += f" And {'; '.join(other)}."
    elif not res["isError"] and name == "run_sql" and _no_values(res["structuredContent"]):
        text += _nothing_matched(p, sql, question)
    elif not res["isError"] and name == "run_sql":
        text += _one_row(res["structuredContent"])
        if lost := drafts.lost_groups(str(args.get("sql") or "")):
            text += f"\nThese rows do not say which {', '.join(lost)} they are for: add it to the SELECT list."
        if other := _asked_group(p, question, sql):
            text += f"\nNote: {other}."
        turn.doubt = ""
        if other := asked.missed(question, sql, lambda ns, table: _columns(p, ns, table)):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.ends_early(
            question, sql, lambda ns, table: _columns(p, ns, table), lambda q: _rows_of(p, q)
        ):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.as_flag(question, sql, lambda ns, table: _columns(p, ns, table), lambda q: _rows_of(p, q)):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.too_few(question, sql, res["structuredContent"], lambda ns, table: _columns(p, ns, table)):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.wrong_end(question, sql, res["structuredContent"]):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.counted(sql, res["structuredContent"], lambda ns, table: _columns(p, ns, table)):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.old_year(
            question, sql, lambda ns, table: _columns(p, ns, table), lambda q: _rows_of(p, q), _today().year
        ):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif turn.no_count and (other := asked.kept_filter(question, sql, turn.no_count)):
            turn.doubt = turn.doubts[sql] = other
            text += f"\nDo not answer from this result yet: {other}."
        elif other := asked.alike(sql, res["structuredContent"], lambda ns, table: _columns(p, ns, table)):
            text += f"\nNote: {other}."
        elif other := asked.unfinished(
            sql, res["structuredContent"], lambda ns, table: _columns(p, ns, table), lambda q: _rows_of(p, q)
        ):
            text += f"\nNote: {other}."
        if not turn.doubt and (second := asked.second_list(question, sql, lambda ns, table: _columns(p, ns, table))):
            turn.second = second
            text += "\n" + SECOND_LIST.format(column=second[0], sql=second[1])
        if other := asked.older_change(
            question, sql, lambda ns, table: _columns(p, ns, table), lambda q: _rows_of(p, q)
        ):
            text += f"\nNote: {other}."
        if names := asked.meanings(
            sql, res["structuredContent"], lambda ns, table: _about(p, ns, table), lambda q: _rows_of(p, q)
        ):
            text += f"\nWhat the codes mean. Answer with these names:\n{names}"
    if not res["isError"] and name == "query_metric" and (other := _not_a_count(question, res["structuredContent"])):
        text += f"{other}."
        listed = mcp.call_tool(p, {"name": "list_metrics", "arguments": {}})
        known = [] if listed["isError"] else listed["structuredContent"]["metrics"]
        name = res["structuredContent"]["metric"]
        turn.no_count = next((m for m in known if m["name"] == name), {})
    if not res["isError"] and name == "search_rows":
        found = res["structuredContent"]
        for row, source in zip(found["rows"], ai_columns.sources(found), strict=False):
            # The file name, row ID and title are not evidence that a sentence appears in the passage.
            values = dict(zip(found["columns"], row, strict=False))
            turn.passages.append((str(values.get("text") or ""), source))
    if not res["isError"] and name in SEARCHES:
        text += _pipeline_note(p, str(args.get("query") or ""))
        found = res["structuredContent"]
        if name == "find_tables":
            text += _with_columns(p, found["tables"], question)
        # The search of a small model can be shorter than the question, and leave out the word that counts.
        if missing := found.get("not_loaded_yet") or mcp.not_loaded(question).get("not_loaded_yet"):
            if "not_loaded_yet" not in found:
                text += "\n" + json.dumps({"not_loaded_yet": missing})
            text += _not_loaded_note(p, missing)
            turn.missing += [x["pipeline"] for x in missing if x["pipeline"] not in turn.missing]
    if not res["isError"] and name == "table_usage":
        text += _usage_note(p, args, res["structuredContent"])
    if len(text) > RESULT_CHARS:
        text = text[:RESULT_CHARS] + f"... [truncated {len(text) - RESULT_CHARS} characters]"
    return text, not res["isError"]


def _sources(text: str, turn: Turn) -> str:
    """Supply missing sources of direct quotes and distinguish them from passages the model only read."""
    if not turn.passages:
        return ""

    def quoted(passage: str) -> bool:
        return any(len(s) > 15 and s in text for s in re.split(r"[.!?]?\s*\n|[.!?]\s+", passage))

    used = [source for passage, source in turn.passages if quoted(passage)]
    read = list(dict.fromkeys(used or [source for _, source in turn.passages]))
    # "page 30" is not "page 3". Keep naming missing sources even if the answer mentions another page.
    missing = [name for name in read if not re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", text)]
    if not missing or (not used and any(name.split(", page ")[0] in text for name in read)):
        return ""
    return f"\n\n{'Source' if used else 'Passages read'}: {'; '.join(missing[:3])}."


def _today() -> date:
    return datetime.now(UTC).date()


def _system(p: Principal, tools: list[dict[str, Any]]) -> str:
    """The instructions, without the rules that name a tool the model is not offered (ADR-0076). They name the role but
    not the user, so that everyone with a role shares the part a local model has already read (ADR-0063)."""
    missing = _all_tool_names() - {t["function"]["name"] for t in tools}
    intro, *rules = SYSTEM.format(role=p.role).split("\n- ")
    kept = [r for r in rules if missing.isdisjoint(re.findall(r"\w+", r))]
    if not p.has_role("engineer") and "propose_query" not in missing:  # not for unattended work
        kept.append(NO_ENGINEER.format(role=p.role))
    system = "\n- ".join([intro, *kept]).rstrip() + "\n"
    if "query_metric" not in missing:
        system += METRICS_HEADER.format(metrics="\n".join(f"- {m}" for m in metric_defs.names_for_prompt()))
    if "explain_metric_change" not in missing:
        system += CHANGE_HEADER
    if "review_metrics" not in missing:
        system += REVIEW_HEADER
    if "whats_new" not in missing:
        system += NEWS_HEADER
    if "forecast_metric" not in missing:
        system += NEXT_HEADER
    if "forecast_series" not in missing:
        system += SERIES_HEADER
    if "list_trained_models" not in missing:
        system += MODELS_HEADER.format(models="\n".join(f"- {ask_model.for_prompt(t)}" for t in ask_model.known()[:20]))
    if "ask_model" not in missing:
        system += ASK_HEADER
    if "search_rows" not in missing:
        system += SEARCH_HEADER.format(tables=", ".join(ai_columns.searchable()))
    today = _today()
    system += f"\nToday is {today:%A}, {today.isoformat()} (UTC).\n"  # last, so that what comes before stays the same
    notes = memories_of(p.id)
    if notes:
        system += MEMORY_HEADER.format(notes="\n".join(f"- {json.dumps(n)}" for n in notes))
    return system


def warm(p: Principal) -> bool:
    """Have the local model read this user's instructions and tools before they ask (ADR-0063)."""
    tools = tool_specs(p)
    return llm.warm([{"role": "system", "content": _system(p, tools)}, {"role": "user", "content": "hi"}], tools)


def run(
    p: Principal,
    history: list[dict[str, Any]],
    on_step: Callable[[dict[str, Any]], None] | None = None,
    unattended: bool = False,
) -> Turn:
    """Answer the last user message in ``history``, calling tools as needed (at most the configured steps).
    ``on_step`` is called with each tool step as soon as it finishes (for live progress, ADR-0047).
    An answer in ``history`` can hold values of tables, unless its ``rows`` says no (ADR-0255).
    ``unattended`` is for work nobody asked for (ADR-0071): only the local model, and nothing to propose to anyone."""
    s = get_settings()
    said = "\n".join(m["content"] for m in history if m["role"] == "user")
    tools = tool_specs(p, said, drafts_too=unattended)
    if unattended:
        tools = [t for t in tools if not t["function"]["name"].startswith("propose_")]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _system(p, tools)},
        *({"role": m["role"], "content": m["content"]} for m in history),
    ]
    offered_tools = {t["function"]["name"] for t in tools}
    turn = Turn()
    question = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
    held_rows = any(m.get("rows", m["role"] == "assistant") for m in history)
    known = checked.everything() if "run_sql" in offered_tools else []
    if fitting := checked.close_to(question, known):
        messages[0]["content"] += CHECKED_HEADER.format(queries=checked.for_prompt(fitting))
    challenged = offered = claimed = told = doubted = finished = listed = looked = renewed = False

    def offer_drafts() -> None:
        nonlocal tools, offered_tools
        if MORE_TOOLS in offered_tools:
            rest = messages[0]["content"].removeprefix(_system(p, tools))
            tools = tool_specs(p, said, drafts_too=True)
            offered_tools = {t["function"]["name"] for t in tools}
            messages[0]["content"] = _system(p, tools) + rest

    # Asked once at most, and not when an alert was tried: then the model knows what it was about.
    alert = "propose_metric_alert" in offered_tools and bool(TELL_ME.search(question))
    empty = 0  # replies without text or a tool call
    sources = [_today().isoformat(), checked.for_prompt(fitting), *(m["content"] for m in history)]
    for step in range(s.assistant_agent_max_steps + 1):
        local_only = unattended or ((held_rows or turn.rows_seen) and not s.assistant_cloud_rows)
        last = step == s.assistant_agent_max_steps
        # After a second empty reply the model is to answer from what it has.
        final = last or empty > 1
        if last and messages[-1].get("content") != ANSWER_NOW:
            messages.append({"role": "user", "content": ANSWER_NOW})
        # The tools stay, because they stand at the start of the prompt: without them a local model reads all of it
        # again, which takes longer than all steps before (ADR-0227). They go only if it calls one anyway.
        done = llm.complete(messages, tools=tools, local_only=local_only)
        if final and done.tool_calls and not done.cut_off:
            done = llm.complete(messages, tools=None, local_only=local_only)
        turn.model, turn.provider = done.model, done.provider
        if done.cut_off:  # more steps would only make the prompt longer, and a cut-off tool call is not usable
            text = re.sub(r"<think>.*?(</think>|$)", "", done.text, flags=re.S).strip()
            turn.answer = f"{text}\n\n{CUT_OFF}".strip()
            return turn
        if not done.tool_calls or final:
            text = re.sub(r"<think>.*?</think>", "", done.text, flags=re.S).strip()
            if not text and not last and empty < 2:
                empty += 1
                messages.append({"role": "user", "content": NUDGE if empty == 1 else ANSWER_NOW})
                continue
            if text and not (told or last or unattended or empty > 1):
                can_propose = "propose_pipeline_run" in offered_tools
                if missing := _missing_now(p, question, text, turn, can_propose):
                    told = True
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": missing})
                    continue
            if text and "find_tables" in offered_tools and not (turn.proposals or last or looked):
                put_off = bool(turn.steps and PUT_OFF.search(text))
                if (put_off or DENIES.search(text)) and (empty < 2 or turn.steps):
                    looked = True
                    args = {"query": " ".join(question.split())[:300]}
                    before = list(turn.steps)
                    found, ok = _call(p, "find_tables", args, turn, question)
                    if ok and (not before or _unread(found, before, put_off)):
                        turn.steps.append({"tool": "find_tables", "arguments": args, "ok": ok})
                        if on_step:
                            on_step(turn.steps[-1])
                        empty = 0  # also when it was sent to answer because it went round in circles
                        sources.append(found)
                        messages.append({"role": "assistant", "content": text})
                        ask = DO_NOW if put_off else UNREAD if before else LOOKED
                        messages.append({"role": "user", "content": ask.format(found=found, question=question)})
                        continue
            if text and turn.doubt and not (doubted or last or empty > 1):
                doubted = True
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": DOUBT.format(why=turn.doubt)})
                continue
            if text and turn.result and not (renewed or last or empty > 1):
                if older := asked.stops_early(question, text, *turn.result, _today().year):
                    renewed = True
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": NEWER.format(why=older, question=question)})
                    continue
            used = any(x["ok"] for x in turn.steps)
            unknown, wrong = grounding.check(text, sources, used)
            turn.unverified = [*unknown, *(f"{w.shown} (correct: {w.sum})" for w in wrong)]
            # A wrong sum comes with the right one, so the model needs no tool to correct it.
            if (wrong or (unknown and empty < 2)) and not last and not challenged:
                challenged = True
                asks = [CHECK_NUMBERS.format(numbers=", ".join(unknown))] if unknown and empty < 2 else []
                if wrong:
                    numbers, sums = ", ".join(w.shown for w in wrong), "; ".join(w.sum for w in wrong)
                    asks.append(CHECK_SUMS.format(numbers=numbers, sums=sums))
                    sources.append(sums)
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": " ".join(asks)})
                continue
            if CLAIM.search(text) and not (turn.proposals or last or claimed or empty > 1):
                claimed = True
                offer_drafts()
                messages.append({"role": "assistant", "content": text})
                messages.append(
                    {"role": "user", "content": NOTHING_DONE if unattended else _insist(p, question, NOTHING_DONE)}
                )
                continue
            tried = any(x["tool"] == "propose_metric_alert" for x in turn.steps)
            if alert and not (tried or turn.proposals or last or empty > 1):
                alert = False
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": ALERT_NOW})
                continue
            may_propose = any(t["function"]["name"].startswith("propose_") for t in tools)
            # A note about what the user wants is not what they asked for, unless they asked to have it noted.
            proposed = [x for x in turn.proposals if x["kind"] != "memory" or SAYS_NOTE.search(question)]
            if OFFER.search(text) and may_propose and not (proposed or last or offered or empty > 1):
                offered = True
                offer_drafts()
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": _insist(p, question, PROPOSE_NOW)})
                continue
            if used and not (finished or last or empty > 1) and (rest := asked.left_open(question, text)):
                finished = True
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": OTHER_HALF.format(offer=rest, question=question)})
                continue
            if turn.second and not (listed or last or empty > 1):
                column, sql = turn.second
                if not any(x["ok"] and asked.ranked_by(str(x["arguments"].get("sql")), column) for x in turn.steps):
                    listed = True
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": SECOND_NOW.format(column=column, sql=sql)})
                    continue
            if any(m["role"] == "user" for m in messages[len(history) + 1 :]):  # it was sent back
                text = without_sorry(text)
            if CLAIM.search(text) and not turn.proposals:
                text += f"\n\n{NOT_CHANGED}"
            if text and turn.doubt:
                text += f"\n\n{DOUBTED.format(why=asked.reason(turn.doubt))}"
            elif text and renewed and turn.result:  # still an old year: the reader gets the new ones
                if older := asked.stops_early(question, text, *turn.result, _today().year):
                    text += f"\n\n{DOUBTED.format(why=older)}"
            if text and "propose_pipeline_run" in offered_tools:
                text = _propose_load(p, question, text, turn) or text
            if text and not unattended:
                text += _not_loaded_yet(p, text, turn, "propose_pipeline_run" in offered_tools)
            turn.source_footer = _sources(text, turn) if text else ""
            turn.answer = text + turn.source_footer if text else "I could not find an answer with the tools I have."
            turn.checked = checked.used(turn.steps, known)
            if not unattended:
                _queries_in_answer(p, text, turn, [m["content"] for m in history])
            return turn
        messages.append({"role": "assistant", "content": done.text or None, "tool_calls": done.tool_calls})
        stuck = False
        for call in done.tool_calls:
            name, args = _args(call)
            before = [x["ok"] for x in turn.steps if (x["tool"], x["arguments"]) == (name, args)]
            stuck = stuck or len(before) + 1 >= MAX_SAME_CALL
            if unattended and name.startswith("propose_"):
                text, ok = f"Error: unknown tool {name!r}", False
            elif any(before) and name.startswith("propose_"):
                text, ok = "You already proposed exactly this. Tell the user about it.", True
            elif len(before) > 1:
                text, ok = STUCK.format(n=len(before)), before[-1]
            elif name == MORE_TOOLS and not unattended:
                offer_drafts()
                text, ok = "You have these tools now. Call the one that does what the user asked for.", True
            elif any(before) and name == "run_sql" and (sql := asked.better(turn.doubts.get(str(args.get("sql")), ""))):
                args = {**args, "sql": sql}
                if {"tool": name, "arguments": args, "ok": True} in turn.steps:
                    text, ok = HAVE_IT, True
                else:
                    text, ok = _call(p, name, args, turn, question)
                    text = RAN_INSTEAD.format(sql=sql) + text
            else:
                text, ok = _call(p, name, args, turn, question)
                if ok and name == "list_models" and args.get("model"):
                    offer_drafts()
                    if "propose_model_edit" in offered_tools:
                        text += EDIT_MODEL
                if before and ok:
                    text += SAME_WRONG if str(args.get("sql")) in turn.doubts else f"\n{SAME_CALL}"
                elif before:
                    text += "\nYou made exactly this call before and it failed the same way. Change the arguments."
            turn.steps.append({"tool": name, "arguments": args, "ok": ok})
            if on_step:
                on_step(turn.steps[-1])
            sources.append(text)
            messages.append({"role": "tool", "tool_call_id": str(call.get("id") or name), "content": text})
        if stuck:
            empty = 2
            messages.append({"role": "user", "content": ANSWER_NOW})
    return turn
