# 0044. Free-first open models, local first, with cloud fallback

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0030 (workspace assistant)

## Context
OpenLakehouse is to be agentic and AI-native, always on current state-of-the-art open models and open-source
tools, free first, local and cloud. ADR-0030 shipped one OpenAI-compatible endpoint and a 2024 default model
(`qwen2.5-coder:7b`). Open models move monthly, hosts range from laptops to GPU servers, and free cloud tiers are
rate-limited and change without notice, so one hard-coded model is always out of date and one endpoint is a single
point of failure.

## Decision
- **One provider chain** (`openlakehouse.llm`) behind every AI feature. It is tried in order: the local endpoint
  (`OLH_ASSISTANT_URL`), then each cloud provider listed in `OLH_ASSISTANT_FALLBACKS` that has an API key. Failures
  (unreachable, timeouts, any non-200 such as 429 rate limits) move to the next provider; the error names every
  attempt. Answers report which provider and model produced them, and the audit log records it.
- **Cloud is opt-in twice**: a provider is used only when it is listed *and* given a key. Cloud providers receive
  exactly what the local model does (the question and readable table schemas, never rows), and the status endpoint
  and the Ask panel say which cloud providers can receive it.
- **Free tiers serving open-weight models** are the presets: OpenRouter (`z-ai/glm-5.3:free`), Cerebras
  (`qwen-3.8-27b`), Groq (`openai/gpt-oss-120b`) and Hugging Face Inference Providers (`Qwen/Qwen4-35B-A3B`). Each
  model is overridable (`OLH_ASSISTANT_<NAME>_MODEL`). Proprietary models are not presets; any OpenAI-compatible
  endpoint still works as the local URL.
- **Local tiers by host size** (Ollama, Apache-2.0 weights, checked 2026-12-18): small `bonsai-2:9b` (3.2 GB),
  medium `inkling-2-mini:26b-a5b` (20 GB, 5B active), large `qwen4:35b-a3b` (37 GB, 3B active). `./olh assistant
  enable` without a model picks the largest tier that fits the host's RAM next to the platform (< 40 GB small,
  < 64 GB medium, else large) and sets the model server's memory limit; `./olh assistant models` lists them.
  Ollama moves to 0.40.24.
- **Reasoning off by default for the local model** (`OLH_ASSISTANT_REASONING_EFFORT=none`): on CPU the small tier
  took 163 s per answer with low reasoning and 18 s without, and answered the real-model SQL test 3 of 3 without it.
  GPU hosts can raise it.
- `docs/ai-models.md` records the current picks and how to re-check them; the picks are reviewed when a new open
  model family ships, not frozen until the next major release.

## Consequences
- The assistant works on hosts without a GPU and without internet (local only), and keeps working through local
  outages when an operator opts into a free cloud fallback.
- The default model is a 20 GB download for medium hosts; small hosts get 3.2 GB. Operators can pin any Ollama tag.
- Free tiers can drop a model at any time: the chain falls through to the next provider, and the model override
  fixes a preset without a release.
- The next steps (ROADMAP M9) build on this chain: a tool-using workspace agent with approval for changes, AI
  features across the product, and OAuth plus approved write tools for external MCP agents.
