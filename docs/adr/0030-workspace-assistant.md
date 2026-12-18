# 0030. Workspace assistant: natural language to SQL with a local model

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0025 (MCP server)

## Context
M7 asks for an in-workspace assistant (an open, self-hosted alternative to proprietary data assistants): ask a question in plain
language and get SQL, and explain a query. The platform must stay self-hosted with no SaaS dependency, no data may
leave the deployment by default, and an LLM's output cannot be trusted.

## Decision
1. **Provider protocol, not a provider.** The API calls one OpenAI-compatible `POST {OLH_ASSISTANT_URL}/chat/completions`
   (non-streaming, temperature 0) with `httpx`, which is already locked. Ollama, vLLM, llama.cpp server and hosted
   providers all speak it, so no SDK is added. Off unless `OLH_ASSISTANT_URL` is set; `/api/assistant/status`
   and the capability registry report whether it is configured.
2. **Bundled default: Ollama (MIT), opt-in.** `./olh assistant enable [MODEL]` turns on the `assistant` compose
   profile (`ollama/ollama:0.40.18`, non-root, read-only root filesystem, no published port, model volume, memory
   limit) and pulls the model, `qwen2.5-coder:7b` by default (Apache-2.0 weights, downloaded by the operator, never
   redistributed by us). The image is large (about 3.4 GB) and models need several GB of RAM, so it is never on by
   default.
3. **Minimal context.** The prompt carries the question and the schemas (table and column names and types) of at
   most `OLH_ASSISTANT_MAX_TABLES` (8) tables visible to the read-only catalog, chosen by name overlap with the
   question (pinned tables first, Gold before Silver before Bronze). Never table rows, statistics or samples.
   Pointing `OLH_ASSISTANT_URL` at a hosted provider sends exactly that; the UI says what is sent and to which host.
4. **Untrusted output.** A suggestion is valid only if it parses as exactly one query (`SELECT`/`WITH`), passes the
   same SQL guard the SQL service uses (read-only access; DuckDB), and reads only fully qualified tables that were
   in its context (no table functions such as `read_csv`). Otherwise the error goes back to the model once; a
   second failure is returned with `valid: false` and the reason.
5. **Never executes.** The assistant endpoints have no path to the query engines. The user puts the SQL in the
   editor and runs it like any query, with their own role, history and audit.
6. **Access and load.** Analyst role or higher (the SQL editor's role); every call is audited (`assistant.sql`,
   `assistant.explain`). At most two model calls run at once per API process; more get 429.

## Consequences
- Works offline once a model is pulled, on CPU (a 1.5B coder model answered the real-model test questions in about
  5 s each on the CI-class sandbox; 7B is better and slower).
- Unit tests cover selection, parsing, validation, repair, roles, errors and the no-rows rule against a stub HTTP
  model; e2e and browser suites run against a scripted model fixture on the platform network; an optional test
  (`apps/api/tests/test_assistant_model.py`, `OLH_ASSISTANT_TEST_URL`) checks that a real model's answers execute
  to the right results.
- Not yet: chat history, multi-turn refinement, retrieval over table documentation, MCP-style tool use by the
  in-workspace assistant, GPU scheduling for the model server.
