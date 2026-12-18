# AI models: free first, local first (ADR-0044)

OpenLakehouse runs every AI feature on open-weight models. The local model is tried first; free cloud tiers are an
opt-in fallback. Picks below were checked on 2026-12-18 against the Ollama library, the providers' model lists and
the models' Hugging Face licences.

## Local (Ollama)

| Tier | Ollama tag | Download | Licence | Fits |
|---|---|---|---|---|
| small | `bonsai-2:9b` | 3.2 GB | Apache-2.0 | under 40 GB RAM, CPU only (3 of 3 real SQL questions correct on CPU, 85 s in total) |
| medium | `inkling-2-mini:26b-a5b` | 20 GB | Apache-2.0 | 40 to 63 GB RAM; mixture of experts, 5B active |
| large | `qwen4:35b-a3b` | 37 GB | Apache-2.0 | 64 GB RAM or a 48 GB GPU; mixture of experts, 3B active |

```bash
./olh assistant enable            # picks the tier for this host and sets OLH_ASSISTANT_MEM_LIMIT
./olh assistant enable large      # or small, medium, or any Ollama tag such as qwen3.8:27b
./olh assistant models            # tiers, this host's RAM and its pick
```

Semantic search (ADR-0049) uses the embedding model `qwen3-embedding:0.6b` (0.6 GB, Apache-2.0) on the same
endpoint; `./olh assistant pull` downloads it too. `OLH_ASSISTANT_EMBEDDING_MODEL` picks another (empty: off).

Reasoning is off for the local model (`OLH_ASSISTANT_REASONING_EFFORT=none`): thinking models on CPU take minutes
per answer otherwise. On a GPU set it to `low`, `medium` or `high`.

## Free cloud fallbacks (opt-in)

Add the provider to `OLH_ASSISTANT_FALLBACKS` (comma-separated, tried in order) **and** set its key in `.env`, then
run `./olh up`. A provider without a key is never called. Cloud providers receive the same as the local model: your
question and the names and types of readable tables' columns, never rows.

| Name | Endpoint | Default model | Licence | Key setting |
|---|---|---|---|---|
| `openrouter` | openrouter.ai | `z-ai/glm-5.3:free` | open weights (GLM) | `OLH_ASSISTANT_OPENROUTER_API_KEY` |
| `cerebras` | api.cerebras.ai | `qwen-3.8-27b` | Apache-2.0 | `OLH_ASSISTANT_CEREBRAS_API_KEY` |
| `groq` | api.groq.com | `openai/gpt-oss-120b` | Apache-2.0 | `OLH_ASSISTANT_GROQ_API_KEY` |
| `huggingface` | router.huggingface.co | `Qwen/Qwen4-35B-A3B` | Apache-2.0 | `OLH_ASSISTANT_HUGGINGFACE_API_KEY` |

Override a model with `OLH_ASSISTANT_<NAME>_MODEL`. Free tiers have daily limits and change their model lists; the
chain moves to the next provider on any failure, including rate limits (HTTP 429).

```bash
OLH_ASSISTANT_FALLBACKS=openrouter,cerebras
OLH_ASSISTANT_OPENROUTER_API_KEY=...
OLH_ASSISTANT_CEREBRAS_API_KEY=...
```

## Keeping the picks current
Open models change monthly. When a new open family ships, check: the Ollama library (tools capability, sizes),
the model's licence on Hugging Face (prefer Apache-2.0 or MIT), and the real-model SQL test
(`OLH_ASSISTANT_TEST_URL=http://127.0.0.1:11434/v1 OLH_ASSISTANT_TEST_MODEL=<tag> uv run pytest
apps/api/tests/test_assistant_model.py`). Then update `openlakehouse.llm` (`LOCAL_TIERS`, `CLOUD_PRESETS`), `./olh`
(`assistant_tier_model`) and this page together; `apps/api/tests/test_assistant_cli.py` checks that the CLI and
`LOCAL_TIERS` agree.
