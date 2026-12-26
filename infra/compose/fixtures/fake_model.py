"""Scripted OpenAI-compatible chat-completions server for the assistant e2e tests (ADR-0030). Stdlib only.

It stands in for a real model so the suite is deterministic and needs no weights. It answers from the
question and only from tables present in the system prompt the platform sent, so the tests also prove that
the platform built the prompt from the live catalog:

  "count rows per symbol"  -> a grouped count over lakehouse.gld_markets.fct_daily_features (if in the prompt)
  "drop ..."               -> a DROP TABLE statement, every time (the platform must refuse it)
  explanations             -> a fixed sentence
  model data tests         -> not_null on the first output column, min_rows 1, and one invalid test (ADR-0048)
  embeddings (/v1/embeddings) -> hashed bag of words, so shared words mean similar texts (ADR-0049)
  a picture (ADR-0101)     -> "Invoice 4711 was paid in May."
  table documentation      -> "The <column> column." for every column listed in the request (ADR-0046)
  agent requests (tools)   -> "how many feature rows": a run_sql tool call, then an answer quoting the row count
                              from the tool result; "refresh markets": a propose_pipeline_run tool call
  "load the file X into Y" -> a propose_load_files tool call (ADR-0102)
  failed runs (ADR-0071)   -> a get_run tool call, then "The run stopped with: <its error>"

GET /last returns the most recent request body, so tests can check what the platform sent to the model.
Requests about failed runs are left out: the platform sends those by itself, at any moment.
"""

from __future__ import annotations

import json
import re
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TABLE = "lakehouse.gld_markets.fct_daily_features"
LAST: dict = {}
LOAD = re.compile(r"load the files? (\S+) into (\S+)")
FAILED_RUN = re.compile(r"^Run (\w+) of the pipeline \S+ failed\.")


def first_question(messages: list[dict]) -> str:
    return next((m["content"] for m in messages if m["role"] == "user"), "")


def agent_step(messages: list[dict], tools: list[dict]) -> dict:
    """One agent step (ADR-0045): a tool call, or the final answer once a tool result is in the conversation."""
    question = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "").lower()
    results = [m for m in messages if m["role"] == "tool"]
    names = {t["function"]["name"] for t in tools}
    if results:
        try:
            data, _ = json.JSONDecoder().raw_decode(results[-1]["content"])  # a note for the model can follow
        except ValueError:
            return {"content": f"The tool failed: {results[-1]['content'][:200]}"}
        if FAILED_RUN.match(first_question(messages)):
            return {"content": f"The run stopped with: {data['run']['error']}"}
        if "rows" in data:
            return {"content": f"{TABLE} has {data['rows'][0][0]} rows."}
        return {"content": "Done: " + results[-1]["content"][:200]}
    if (m := FAILED_RUN.match(first_question(messages))) and "get_run" in names:
        return {"content": None, "tool_calls": [_call("get_run", {"run_id": m.group(1)})]}
    if "how many feature rows" in question and "run_sql" in names:
        args = {"sql": f"SELECT count(*) AS n FROM {TABLE}"}
        return {"content": None, "tool_calls": [_call("run_sql", args)]}
    if "refresh markets" in question and "propose_pipeline_run" in names:
        args = {"pipeline": "markets_medallion", "params": {}, "reason": "You asked to refresh markets."}
        return {"content": None, "tool_calls": [_call("propose_pipeline_run", args)]}
    if (m := LOAD.match(question)) and "propose_load_files" in names:
        args = {"path": m.group(1), "table": m.group(2), "new_files_too": "every new one" in question}
        return {"content": None, "tool_calls": [_call("propose_load_files", args)]}
    return {"content": "I cannot help with that using my tools."}


def embedding(text: str) -> list[float]:
    """A deterministic stand-in for an embedding (ADR-0049): a hashed bag of words, so texts sharing words are
    close. "price" and "close" share a slot, so a question about prices finds the daily features table."""
    v = [0.0] * 64
    for w in re.findall(r"[a-z]+", text.lower()):
        w = {"prices": "close", "price": "close", "closing": "close"}.get(w, w)
        v[zlib.crc32(w.encode()) % 64] += 1.0
    return v


def _call(name: str, args: dict) -> dict:
    return {"id": "call-1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def answer(messages: list[dict]) -> str:
    system = messages[0]["content"] if messages else ""
    question = next((m["content"] for m in messages if m["role"] == "user"), "").lower()
    if system.startswith("Explain"):
        return "Counts the rows for each symbol."
    if system.startswith("You write data tests"):
        user = next((m["content"] for m in messages if m["role"] == "user"), "")
        cols = next((line for line in user.splitlines() if line.startswith("Output columns: ")), "")
        first = cols.removeprefix("Output columns: ").split(",")[0].strip()
        tests = [{"type": "not_null", "column": first}, {"type": "min_rows", "min_rows": 1}, {"type": "bogus"}]
        return json.dumps({"tests": tests})
    if system.startswith("You process one record"):
        return json.dumps({"label": "bad" if "leak" in question else "good"})
    if system.startswith("You define business metrics"):
        rows = {"name": "e2e_drafted_rows", "description": "Number of rows", "expression": "count(*)"}
        return json.dumps({"metrics": [rows, {"name": "e2e_drafted_wrong", "expression": "sum(no_such_column)"}]})
    if system.startswith("You document tables"):
        user = next((m["content"] for m in messages if m["role"] == "user"), "")
        names = [line[2:].split(" ", 1)[0] for line in user.splitlines() if line.startswith("- ")]
        table = user.splitlines()[0].removeprefix("Table: ")
        return json.dumps({"table": f"Documentation for {table}.", "columns": {n: f"The {n} column." for n in names}})
    if "drop" in question:
        return json.dumps({"sql": f"DROP TABLE {TABLE}", "explanation": "Drops the table."})
    if "count rows per symbol" in question:
        if f"{TABLE}(" not in system:
            return json.dumps({"sql": "", "explanation": f"{TABLE} is not among the tables I was given."})
        sql = f"SELECT symbol, count(*) AS n FROM {TABLE} GROUP BY symbol ORDER BY symbol"
        return "```json\n" + json.dumps({"sql": sql, "explanation": "Rows per symbol."}) + "\n```"
    return json.dumps({"sql": "", "explanation": "I cannot answer that from these tables."})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"ok": True})
        if self.path == "/last":
            return self._send(200, LAST)
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        if self.path == "/v1/embeddings":
            data = [{"index": i, "embedding": embedding(t)} for i, t in enumerate(body.get("input") or [])]
            return self._send(200, {"data": data, "model": body.get("model")})
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": "not found"})
        said = (body.get("messages") or [{}])[-1].get("content")
        if isinstance(said, list):  # text recognition (ADR-0101)
            ok = said[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            text = "Invoice 4711 was paid in May." if ok else ""
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": text}}]})
        if not FAILED_RUN.match(first_question(body.get("messages", []))):
            LAST.clear()
            LAST.update(body)
        if body.get("tools") or any(m.get("role") == "tool" for m in body.get("messages", [])):
            msg = agent_step(body.get("messages", []), body.get("tools") or [])
        else:
            msg = {"content": answer(body.get("messages", []))}
        return self._send(200, {"choices": [{"message": {"role": "assistant", **msg}}]})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()  # noqa: S104 — test fixture on the platform network
