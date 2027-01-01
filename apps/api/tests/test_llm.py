"""Model provider chain (ADR-0044): local first, opted-in free cloud fallbacks, tool calls passed through."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from openlakehouse import llm
from openlakehouse.config import get_settings


class Endpoint:
    """A minimal OpenAI-compatible /chat/completions server."""

    def __init__(self, content="hi", status=200, tool_calls=None):
        self.content, self.status, self.tool_calls = content, status, tool_calls
        self.requests: list[dict] = []
        ep = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                ep.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                msg = {"role": "assistant", "content": ep.content}
                if ep.tool_calls:
                    msg["tool_calls"] = ep.tool_calls
                data = json.dumps({"choices": [{"message": msg}]}).encode()
                self.send_response(ep.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def settings(monkeypatch):
    for k in (
        "URL",
        "MODEL",
        "API_KEY",
        "FALLBACKS",
        "OCR_MODEL",
        "REASONING_EFFORT",
        "OPENROUTER_API_KEY",
        "GROQ_API_KEY",
        "CEREBRAS_API_KEY",
    ):
        monkeypatch.delenv(f"OLH_ASSISTANT_{k}", raising=False)
    get_settings.cache_clear()

    def set_(**env):
        for k, v in env.items():
            monkeypatch.setenv(f"OLH_ASSISTANT_{k.upper()}", v)
        get_settings.cache_clear()

    yield set_
    get_settings.cache_clear()


def _point(monkeypatch, name, url):
    preset = llm.CLOUD_PRESETS[name]
    monkeypatch.setitem(llm.CLOUD_PRESETS, name, llm.Preset(name, url, preset.model, preset.licence, preset.note))


def test_nothing_configured(settings):
    assert llm.providers() == [] and not llm.configured()
    with pytest.raises(llm.ModelUnavailable, match="not configured"):
        llm.complete([{"role": "user", "content": "x"}])


def test_cloud_needs_both_the_list_and_a_key(settings):
    settings(fallbacks="openrouter,groq,unknown")
    assert llm.providers() == []  # listed but no keys: nothing leaves the host
    settings(groq_api_key="g-1")  # pragma: allowlist secret
    chain = llm.providers()
    assert [p.name for p in chain] == ["groq"] and chain[0].model == llm.CLOUD_PRESETS["groq"].model
    assert chain[0].public() == {"name": "groq", "host": "api.groq.com", "model": chain[0].model, "local": False}
    settings(groq_model="custom/model")
    assert llm.providers()[0].model == "custom/model"


def test_local_first_then_fallback_in_order(settings, monkeypatch):
    local, cloud = Endpoint(status=503), Endpoint(content="from the cloud")
    _point(monkeypatch, "openrouter", cloud.url)
    key = "or-1"  # pragma: allowlist secret
    settings(url=local.url, model="tiny:1b", fallbacks="openrouter", openrouter_api_key=key)
    assert [p.name for p in llm.providers()] == ["local", "openrouter"]
    done = llm.complete([{"role": "user", "content": "q"}])
    assert (done.text, done.provider, done.model) == (
        "from the cloud",
        "openrouter",
        llm.CLOUD_PRESETS["openrouter"].model,
    )
    assert local.requests[0]["body"]["model"] == "tiny:1b" and local.requests[0]["auth"] is None
    # Reasoning is off for the local model by default (minutes per answer on CPU otherwise); cloud gets no such field.
    assert local.requests[0]["body"]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in cloud.requests[0]["body"]
    assert cloud.requests[0]["auth"] == "Bearer or-1" and cloud.requests[0]["path"] == "/v1/chat/completions"

    local.status = 200
    assert llm.complete([{"role": "user", "content": "q"}]).provider == "local"
    assert len(cloud.requests) == 1  # a healthy local model keeps everything on the host


def test_every_failure_is_reported(settings, monkeypatch):
    cloud = Endpoint(status=429)
    _point(monkeypatch, "cerebras", cloud.url)
    settings(url="http://127.0.0.1:9/v1", fallbacks="cerebras", cerebras_api_key="c-1")  # pragma: allowlist secret
    with pytest.raises(llm.ModelUnavailable) as e:
        llm.complete([{"role": "user", "content": "q"}])
    assert "local: endpoint unreachable" in str(e.value) and "cerebras: HTTP 429" in str(e.value)


def test_tools_are_sent_and_tool_calls_returned(settings):
    call = {"id": "c1", "type": "function", "function": {"name": "list_tables", "arguments": "{}"}}
    ep = Endpoint(content=None, tool_calls=[call])
    settings(url=ep.url)
    tools = [{"type": "function", "function": {"name": "list_tables", "parameters": {"type": "object"}}}]
    done = llm.complete([{"role": "user", "content": "q"}], tools=tools)
    assert done.text == "" and done.tool_calls == [call]
    assert ep.requests[0]["body"]["tools"] == tools
    settings(reasoning_effort="")
    llm.complete([{"role": "user", "content": "q"}])
    assert "reasoning_effort" not in ep.requests[1]["body"]


def test_presets_are_open_models_on_https():
    assert set(llm.CLOUD_PRESETS) == {"openrouter", "cerebras", "groq", "huggingface"}
    for p in llm.CLOUD_PRESETS.values():
        assert p.url.startswith("https://") and p.model and p.licence
    assert set(llm.LOCAL_TIERS) == {"small", "medium", "large"}
    assert get_settings().assistant_model == llm.LOCAL_TIERS["medium"][0]


def test_a_picture_is_only_read_by_the_local_model(settings):  # ADR-0101
    ep = Endpoint(content="Total 5\n" * 40 + "End")
    settings(url=ep.url, fallbacks="groq", groq_api_key="k")
    assert not llm.ocr_configured()  # off until a model is chosen
    with pytest.raises(llm.ModelUnavailable, match="OLH_ASSISTANT_OCR_MODEL"):
        llm.read_picture(b"jpeg")
    settings(ocr_model="glm-ocr:q8_0")
    assert llm.ocr_configured() and llm.read_picture(b"jpeg") == "Total 5\nTotal 5\nTotal 5\nEnd"
    body = ep.requests[0]["body"]
    assert body["model"] == "glm-ocr:q8_0"
    assert body["messages"][0]["content"][0]["image_url"]["url"] == "data:image/jpeg;base64,anBlZw=="
    settings(url="http://127.0.0.1:9/v1")
    with pytest.raises(llm.ModelUnavailable, match="unreachable"):
        llm.read_picture(b"jpeg")


class Stops(Endpoint):
    """The server answers with an error the first times, as when the process with the model has ended."""

    def __init__(self, times: int, error: str):
        super().__init__(content="done")
        ep, plain = self, self.server.RequestHandlerClass.do_POST

        def do_POST(handler):  # noqa: N802
            if len(ep.requests) >= times:
                return plain(handler)
            handler.rfile.read(int(handler.headers["Content-Length"]))
            ep.requests.append({})
            if not error:  # the connection ends without an answer
                return handler.connection.close()
            data = json.dumps({"error": {"message": error}}).encode()
            handler.send_response(500)
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)

        self.server.RequestHandlerClass.do_POST = do_POST


@pytest.mark.parametrize("error", ["an error was encountered while running the model: unexpected EOF", ""])
def test_a_local_model_that_stopped_is_asked_once_more(settings, monkeypatch, error):
    monkeypatch.setattr(llm, "AGAIN_AFTER_S", 0)
    ep = Stops(1, error)
    settings(url=ep.url, model="m")
    assert llm.complete([{"role": "user", "content": "x"}]).text == "done"
    assert len(ep.requests) == 2


def test_a_model_that_stops_twice_says_what_to_do(settings, monkeypatch):
    monkeypatch.setattr(llm, "AGAIN_AFTER_S", 0)
    ep = Stops(5, "llama runner process has terminated: signal: killed")
    settings(url=ep.url, model="m")
    with pytest.raises(llm.ModelUnavailable, match="more memory than is free"):
        llm.complete([{"role": "user", "content": "x"}])
    assert len(ep.requests) == 2


def test_other_errors_are_not_tried_again(settings, monkeypatch):
    monkeypatch.setattr(llm, "AGAIN_AFTER_S", 0)
    ep = Stops(5, "the tools are not in the right form")
    settings(url=ep.url, model="m")
    with pytest.raises(llm.ModelUnavailable, match="not in the right form"):
        llm.complete([{"role": "user", "content": "x"}])
    assert len(ep.requests) == 1


def test_usage_records_are_scoped_and_contain_no_request_or_response_text(settings, monkeypatch):
    import httpx

    settings(url="http://127.0.0.1:9/v1", model="local-demo")

    def reply(*args, **kwargs):
        data = {"choices": [{"message": {"content": "sensitive response"}}]}
        return httpx.Response(200, json=data | {"usage": {"prompt_tokens": 12, "completion_tokens": 4}})

    monkeypatch.setattr(llm.httpx, "post", reply)
    with llm.record_attempts() as outer:
        with llm.record_attempts() as attempts:
            llm.complete([{"role": "user", "content": "sensitive prompt"}])
        assert outer == []
        llm.complete([])
    assert len(outer) == len(attempts) == 1 and "sensitive" not in repr(attempts)
    event = attempts[0]
    assert event["outcome"] == "ok" and event["elapsed_ms"] >= 0
    assert event["provider"] == "local" and event["model"] == "local-demo"
    assert event["input_tokens"] == 12 and event["output_tokens"] == 4


def test_rate_limit_and_timeout_have_safe_outcomes(settings, monkeypatch):
    import httpx

    settings(url="http://127.0.0.1:9/v1")
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: httpx.Response(429, text="sensitive prompt"))
    with llm.record_attempts() as attempts:
        with pytest.raises(llm.ModelUnavailable, match="429") as error:
            llm.complete([])
        assert "sensitive" not in str(error.value)

        def timed_out(*args, **kwargs):
            raise httpx.ReadTimeout("sensitive prompt")

        monkeypatch.setattr(llm.httpx, "post", timed_out)
        with pytest.raises(llm.ModelUnavailable):
            llm.complete([])
    assert [a["outcome"] for a in attempts] == ["rate_limited", "timeout"]
    assert all(a["input_tokens"] is None and a["output_tokens"] is None for a in attempts)
    assert "sensitive" not in repr(attempts)


def test_invalid_usage_is_unknown_and_cannot_inflate_the_record(settings, monkeypatch):
    import httpx

    settings(url="http://127.0.0.1:9/v1")
    payload = {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"prompt_tokens": -1, "completion_tokens": True},
    }
    monkeypatch.setattr(llm.httpx, "post", lambda *args, **kw: httpx.Response(200, json=payload))
    with llm.record_attempts() as attempts:
        assert llm.complete([]).text == "ok"
    assert attempts[0]["input_tokens"] is None and attempts[0]["output_tokens"] is None
