# 0049. Semantic catalog search with a local embedding model

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0044 (model providers), ADR-0046 (AI-drafted documentation)

## Context
Catalog search matches substrings of names and column docs. People and agents ask in their own words ("revenue per
client") and the table is called `fct_orders` with a column `amount_eur`. Now that tables carry descriptions
(ADR-0046), an embedding model can match meaning. It must stay free and private, and work without a GPU.

## Decision
- **Model**: `qwen3-embedding:0.6b` (Apache-2.0, 0.6 GB, 32K context, multilingual), served by the same local
  Ollama endpoint (`OLH_ASSISTANT_URL`, OpenAI-compatible `/embeddings`). `OLH_ASSISTANT_EMBEDDING_MODEL` picks
  another; empty turns semantic search off. `./olh assistant pull` downloads it with the chat model. Embeddings are
  local only: cloud fallbacks are not used for them.
- **Texts**: one per table, from metadata only: `namespace.table: description. Columns: name: doc; ...`, at most
  2,000 characters. No rows.
- **Index**: vectors are cached in the API process by a hash of model and text, so a table is embedded again only
  when its metadata changes (at most 20,000 entries). No database table: the index rebuilds itself after a restart.
- **Query**: the question is embedded with a retrieval instruction (instruction-aware models such as Qwen3-Embedding
  rank better with it) and compared by cosine similarity with the tables the caller's own catalog lists, so
  visibility is the caller's.
- **Surfaces**: `GET /api/catalog/semantic-search?q=` (viewer; 503 with the reason when no model), the global
  search box's "related" results under the name matches (hidden when unavailable), and the MCP/agent tool
  `find_tables`.

## Consequences
- The first search after a restart embeds every visible table (about a second per 100 tables on CPU). Later
  searches embed only the question.
- With a real model (`apps/api/tests/test_semantic_model.py`) plain-language questions found the right table among
  four. Ambiguous words still mislead: "jobs" matched an employees table rather than pipeline runs.

## Alternatives considered
- A vector database or pgvector: not needed at catalog scale (thousands of tables); can come later.
- Cloud embedding APIs: rejected as a default; they would send every question out for a feature used constantly.
