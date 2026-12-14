"""Scripted OpenAI-compatible chat-completions server for the assistant e2e tests (ADR-0030). Stdlib only.

It stands in for a real model so the suite is deterministic and needs no weights. It answers from the
question and only from tables present in the system prompt the platform sent, so the tests also prove that
the platform built the prompt from the live catalog:

  "count rows per symbol"  -> a grouped count over lakehouse.gld_markets.fct_daily_features (if in the prompt)
  "drop ..."               -> a DROP TABLE statement, every time (the platform must refuse it)
  explanations             -> a fixed sentence

GET /last returns the most recent request body, so tests can check what the platform sent to the model.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TABLE = "lakehouse.gld_markets.fct_daily_features"
LAST: dict = {}


def answer(messages: list[dict]) -> str:
    system = messages[0]["content"] if messages else ""
    question = next((m["content"] for m in messages if m["role"] == "user"), "").lower()
    if system.startswith("Explain"):
        return "Counts the rows for each symbol."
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
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        LAST.clear()
        LAST.update(body)
        content = answer(body.get("messages", []))
        return self._send(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()  # noqa: S104 — test fixture on the platform network
