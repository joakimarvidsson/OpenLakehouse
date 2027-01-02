"""Model providers for AI features (ADR-0044): free first, local first, with fallback.

Every AI feature talks to an OpenAI-compatible ``/chat/completions`` endpoint. The chain is tried in order:

1. the local endpoint (``OLH_ASSISTANT_URL``: Ollama from ``./olh assistant enable``, or vLLM / llama.cpp server),
2. then each cloud provider named in ``OLH_ASSISTANT_FALLBACKS`` that has an API key, in the order given.

Cloud providers are opt-in twice over (listed *and* given a key) because they receive what the local model
would: the question and table schemas, never rows. The presets below use open-weight models on free tiers;
``OLH_ASSISTANT_<NAME>_MODEL`` overrides a preset's model and ``docs/ai-models.md`` says how the defaults are chosen.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import tracing
from .config import get_settings

log = logging.getLogger(__name__)


class ModelUnavailable(RuntimeError):
    """No provider is configured, or every configured provider failed."""


@dataclass(frozen=True)
class Preset:
    name: str
    url: str
    model: str
    licence: str
    note: str


# Open-weight models on free tiers, reviewed 2026-12-18 (docs/ai-models.md). Free model lists change: keep the
# model overridable and re-check with `scripts/check_models.py`.
CLOUD_PRESETS: dict[str, Preset] = {
    p.name: p
    for p in [
        Preset(
            "openrouter",
            "https://openrouter.ai/api/v1",
            "z-ai/glm-5.3:free",
            "open weights (GLM licence)",
            "free models are rate-limited per day",
        ),
        Preset("cerebras", "https://api.cerebras.ai/v1", "qwen-3.8-27b", "Apache-2.0", "free tier, fast inference"),
        Preset("groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "Apache-2.0", "free tier"),
        Preset(
            "huggingface",
            "https://router.huggingface.co/v1",
            "Qwen/Qwen4-35B-A3B",
            "Apache-2.0",
            "monthly free credits",
        ),
    ]
}

# Local tiers for `./olh assistant enable [small|medium|large]` (Ollama tags; also listed in docs/ai-models.md).
LOCAL_TIERS: dict[str, tuple[str, str]] = {
    "small": ("bonsai-2:9b", "3.2 GB download; laptops and CPU-only hosts under 16 GB RAM"),
    "medium": ("inkling-2-mini:26b-a5b", "20 GB; mixture of experts (5B active), fine on CPU with 32 GB RAM"),
    "large": ("qwen4:35b-a3b", "37 GB; mixture of experts (3B active), 48 GB RAM or a 48 GB GPU"),
}


@dataclass(frozen=True)
class Provider:
    name: str
    url: str
    model: str
    api_key: str | None
    local: bool

    @property
    def host(self) -> str | None:
        return urlsplit(self.url).hostname

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "host": self.host, "model": self.model, "local": self.local}


def providers() -> list[Provider]:
    """The chain, in the order it is tried. Cloud presets without a key are left out."""
    s = get_settings()
    chain: list[Provider] = []
    if s.assistant_url:
        key = s.assistant_api_key.get_secret_value() if s.assistant_api_key else None
        chain.append(Provider("local", s.assistant_url, s.assistant_model, key, True))
    for name in [n.strip().lower() for n in s.assistant_fallbacks.split(",") if n.strip()]:
        preset = CLOUD_PRESETS.get(name)
        key = s.cloud_api_key(name)
        if preset is None or not key:
            continue
        chain.append(Provider(name, preset.url, s.cloud_model(name) or preset.model, key, False))
    return chain


def configured() -> bool:
    return bool(providers())


class ModelStopped(ModelUnavailable):
    """The local model ended in the middle of an answer, most often because the memory ran out (ADR-0230)."""


# What a local server says when the process with the model is gone. It starts a new one for the next request.
STOPPED = re.compile(r"\bEOF\b|runner|process .{0,20}(terminated|no longer running)|connection reset", re.IGNORECASE)
AGAIN_AFTER_S = 3.0


@dataclass(frozen=True)
class Completion:
    text: str
    provider: str
    model: str
    tool_calls: list[dict[str, Any]]
    cut_off: bool = False  # the model stopped because its context was full, not because it was done


def _request(
    p: Provider,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    schema: dict[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    s = get_settings()
    headers = {"Content-Type": "application/json"}
    if p.api_key:
        headers["Authorization"] = f"Bearer {p.api_key}"
    body: dict[str, Any] = {"model": p.model, "messages": messages, "temperature": 0, "stream": False}
    if tools:
        body["tools"] = tools
    if p.local and schema:  # the local server then only lets the model write this shape; callers still check it
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
    if p.local and s.assistant_reasoning_effort:
        body["reasoning_effort"] = s.assistant_reasoning_effort
    return headers, body


_attempts: ContextVar[list[dict[str, Any]] | None] = ContextVar("chat_attempts", default=None)


@contextmanager
def record_attempts() -> Iterator[list[dict[str, Any]]]:
    """Opt in to request-level measurements for this run only. No prompts, completions, endpoints or keys."""
    records: list[dict[str, Any]] = []
    token = _attempts.set(records)
    try:
        yield records
    finally:
        _attempts.reset(token)


def _tokens(usage: Any, name: str) -> int | None:
    value = usage.get(name) if isinstance(usage, dict) else None
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _call(
    p: Provider,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    schema: dict[str, Any] | None = None,
) -> Completion:
    s = get_settings()
    headers, body = _request(p, messages, tools, schema)
    event: dict[str, Any] = {
        "provider": p.name,
        "model": p.model,
        "input_tokens": None,
        "output_tokens": None,
        "outcome": "error",
    }
    start = time.monotonic()
    # The provider's error body may echo credentials, data or a question. Never export it.
    with tracing.tracer().start_as_current_span(
        "chat completion", record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            r = httpx.post(
                p.url.rstrip("/") + "/chat/completions", json=body, headers=headers, timeout=s.assistant_timeout_s
            )
            if r.status_code >= 500 and STOPPED.search(r.text[:1000]):
                event["outcome"] = "stopped"
                raise ModelStopped(f"{p.name}: HTTP {r.status_code}: model stopped")
            if r.status_code != 200:
                event["outcome"] = "rate_limited" if r.status_code == 429 else f"http_{r.status_code}"
                hint = ": tools not in the right form" if "tools are not in the right form" in r.text[:1000] else ""
                raise ModelUnavailable(f"{p.name}: HTTP {r.status_code}{hint}")
            event["outcome"] = "invalid_response"
            try:
                response = r.json()
                choice = response["choices"][0]
                msg = choice["message"]
                calls = msg.get("tool_calls") or []
                if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
                    raise TypeError("malformed tool calls")
                cut_off = choice.get("finish_reason") == "length"
                event.update(
                    outcome="cut_off" if cut_off else "ok",
                    input_tokens=_tokens(response.get("usage"), "prompt_tokens"),
                    output_tokens=_tokens(response.get("usage"), "completion_tokens"),
                )
                return Completion(str(msg.get("content") or ""), p.name, p.model, calls, cut_off)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                raise ModelUnavailable(f"{p.name}: unexpected response") from None
        except (httpx.RemoteProtocolError, httpx.ReadError) as e:
            event["outcome"] = "stopped"
            raise ModelStopped(f"{p.name}: the connection ended before the answer ({type(e).__name__})") from None
        except httpx.HTTPError as e:
            event["outcome"] = "timeout" if isinstance(e, httpx.TimeoutException) else "connection_error"
            raise ModelUnavailable(f"{p.name}: endpoint unreachable ({type(e).__name__})") from None
        finally:
            event["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)
            if (records := _attempts.get()) is not None:
                records.append(event)
            tracing.set_attrs(span, **event)
            if event["outcome"] != "ok":
                tracing.fail(span, event["outcome"])


# --- warming the local model (ADR-0063) ---------------------------------------------------------------------------

WARM_EVERY_S = 300.0  # per prompt prefix: opening the page again soon does not send it again
WARM_TIMEOUT_S = 900.0  # a slow CPU needs minutes to read the prompt; nobody waits on this request itself
_warm_lock = threading.Lock()
_warm_running: tuple[threading.Event, Any] | None = None  # the running warm-up: set when it ends, and its tools
_warm_done: dict[str, float] = {}


def warm(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> bool:
    """Send the prompt to the local model for one token, in the background, so that its prompt cache already holds
    the instructions and tools when a question comes. One at a time per process. False when there is nothing to do.
    Cloud providers are never warmed: it would spend their quota for no gain."""
    global _warm_running
    local = next((p for p in providers() if p.local), None)
    if local is None:
        return False
    headers, body = _request(local, messages, tools)
    body["max_tokens"] = 1
    key = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with _warm_lock:
        now = time.monotonic()
        for k in [k for k, at in _warm_done.items() if now - at > WARM_EVERY_S]:
            del _warm_done[k]
        if _warm_running is not None or key in _warm_done:
            return False
        ended = threading.Event()
        _warm_running = (ended, tools)

    def work() -> None:
        global _warm_running
        try:
            r = httpx.post(
                local.url.rstrip("/") + "/chat/completions", json=body, headers=headers, timeout=WARM_TIMEOUT_S
            )
            ok = r.status_code == 200
        except httpx.HTTPError:
            ok = False  # best effort: the question itself reports a model that is down
        with _warm_lock:
            if ok:
                _warm_done[key] = time.monotonic()
            _warm_running = None
        ended.set()

    threading.Thread(target=work, daemon=True, name="llm-warm").start()
    return True


def _wait_for_warm(tools: list[dict[str, Any]] | None) -> None:
    """A question that comes while its own prompt is being warmed waits for that: sending both at once makes a CPU
    read the same prompt twice. Other prompts (SQL drafts, another role) do not wait."""
    with _warm_lock:
        running = _warm_running
    if running is not None and tools and running[1] == tools:
        running[0].wait(WARM_TIMEOUT_S)


_answers = threading.Condition()
_answering = 0  # questions that the local model works on now
_answered_at = float("-inf")
QUIET_S = 20.0  # between two steps of an answer the model is free for a moment only


@contextmanager
def _answer() -> Iterator[None]:
    global _answering, _answered_at
    with _answers:
        _answering += 1
    try:
        yield
    finally:
        with _answers:
            _answering, _answered_at = _answering - 1, time.monotonic()
            _answers.notify_all()


def wait_until_quiet(timeout_s: float = 600.0) -> None:
    """For work in the background: a question goes first, because both share the processor. After ``timeout_s`` the
    work goes on anyway, so that many questions do not stop it for ever."""
    end = time.monotonic() + timeout_s
    with _answers:
        while (now := time.monotonic()) < end:
            if not _answering and (left := _answered_at + QUIET_S - now) <= 0:
                return
            _answers.wait(end - now if _answering else min(left, end - now))


def _call_again(
    p: Provider, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, schema: dict[str, Any] | None
) -> Completion:
    """A local model that stopped is asked once more: its server starts it again, and the steps before are not lost."""
    try:
        return _call(p, messages, tools, schema)
    except ModelStopped as e:
        log.warning("%s. It is asked once more", e)
    time.sleep(AGAIN_AFTER_S)
    try:
        return _call(p, messages, tools, schema)
    except ModelStopped as e:
        raise ModelUnavailable(
            f"{e}. The model stopped twice in the middle of an answer. Most often it needs more memory than is free: "
            "choose a smaller one with ./olh assistant models"
        ) from None


def complete(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    local_only: bool = False,
    schema: dict[str, Any] | None = None,
) -> Completion:
    """One chat completion from the first provider in the chain that answers. ``local_only`` skips cloud
    providers: callers set it when the messages hold table rows, which never leave the host by default. ``schema`` is
    the JSON shape of the answer."""
    chain = [p for p in providers() if p.local or not local_only]
    if not chain:
        if local_only and providers():
            raise ModelUnavailable(
                "This conversation holds table rows, which are only sent to a local model, and none is configured "
                "(set OLH_ASSISTANT_URL, or OLH_ASSISTANT_CLOUD_ROWS=true to allow cloud fallbacks)"
            )
        raise ModelUnavailable("The assistant is not configured (set OLH_ASSISTANT_URL or a cloud fallback)")
    errors = []
    for p in chain:
        try:
            if p.local:
                _wait_for_warm(tools)
                with _answer():
                    return _call_again(p, messages, tools, schema)
            return _call(p, messages, tools, schema)
        except ModelUnavailable as e:
            errors.append(str(e))
    if local_only and len(chain) < len(providers()):
        errors.append("cloud fallbacks skipped: table rows are only sent to a local model (OLH_ASSISTANT_CLOUD_ROWS)")
    raise ModelUnavailable("; ".join(errors))


def embedding_configured() -> bool:
    s = get_settings()
    return bool(s.assistant_url and s.assistant_embedding_model)


def embed(texts: list[str]) -> list[list[float]]:
    """Embedding vectors from the local endpoint's ``/embeddings`` (ADR-0049). Local only: search runs on every
    keystroke-sized query, and a local model keeps it free and private."""
    s = get_settings()
    if not embedding_configured():
        raise ModelUnavailable("Semantic search needs a local model endpoint (OLH_ASSISTANT_URL)")
    headers = {"Content-Type": "application/json"}
    if s.assistant_api_key:
        headers["Authorization"] = f"Bearer {s.assistant_api_key.get_secret_value()}"
    body = {"model": s.assistant_embedding_model, "input": texts}
    try:
        r = httpx.post(
            s.assistant_url.rstrip("/") + "/embeddings", json=body, headers=headers, timeout=s.assistant_timeout_s
        )
    except httpx.HTTPError as e:
        raise ModelUnavailable(f"local: embeddings endpoint unreachable ({type(e).__name__})") from None
    if r.status_code != 200:
        raise ModelUnavailable(f"local: embeddings HTTP {r.status_code}")
    try:
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        vectors = [[float(x) for x in d["embedding"]] for d in data]
    except (ValueError, KeyError, TypeError):
        raise ModelUnavailable("local: unexpected embeddings response") from None
    if len(vectors) != len(texts):
        raise ModelUnavailable("local: embeddings response has the wrong length")
    return vectors


OCR_TIMEOUT_S = 900.0  # a page takes one to two minutes on a CPU


def ocr_configured() -> bool:
    s = get_settings()
    return bool(s.assistant_url and s.assistant_ocr_model)


def read_picture(jpeg: bytes) -> str:
    """The text in the picture of a page (ADR-0101). Local only: a document is data, like table rows."""
    s = get_settings()
    if not s.assistant_url or not s.assistant_ocr_model:
        raise ModelUnavailable("Text recognition needs a local model (OLH_ASSISTANT_URL, OLH_ASSISTANT_OCR_MODEL)")
    key = s.assistant_api_key.get_secret_value() if s.assistant_api_key else None
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    content = [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": "Text Recognition:"}]
    body = {"model": s.assistant_ocr_model, "messages": [{"role": "user", "content": content}]}
    body |= {"temperature": 0, "stream": False, "max_tokens": 8192}
    try:
        r = httpx.post(
            s.assistant_url.rstrip("/") + "/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=max(s.assistant_timeout_s, OCR_TIMEOUT_S),
        )
    except httpx.HTTPError as e:
        raise ModelUnavailable(f"local: text recognition unreachable ({type(e).__name__})") from None
    if r.status_code != 200:
        raise ModelUnavailable(f"local: text recognition HTTP {r.status_code}")
    try:
        text = str(r.json()["choices"][0]["message"].get("content") or "")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ModelUnavailable("local: unexpected text recognition response") from None
    return without_loops(text)


def without_loops(text: str) -> str:
    """A model that reads a picture can get stuck and write one line again and again. Three in a row are enough."""
    out: list[str] = []
    for line in text.splitlines():
        if line.strip() and len(out) >= 3 and all(x == line for x in out[-3:]):
            continue
        out.append(line)
    return "\n".join(out)
