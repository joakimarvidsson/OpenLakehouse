"""Read text from a public web service: waits and tries again when the service is busy, and says what went wrong."""

from __future__ import annotations

import time
from typing import Any

import httpx

ATTEMPTS = 4


class SourceError(RuntimeError):
    """The service did not answer with data in the format that the pipeline knows."""


def client(transport: httpx.BaseTransport | None = None, headers: dict[str, str] | None = None) -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(120, connect=15), transport=transport, headers=headers)


def get_text(
    http: httpx.Client,
    url: str,
    params: dict[str, str],
    what: str,
    wait_s: float = 1.0,
    missing: str | None = None,
    question: dict[str, Any] | None = None,
) -> str:
    """The body of the answer. ``what`` names the service in the message of an error, and ``missing`` is the answer when
    the service has nothing at this address (404), where that is no error. A ``question`` goes as JSON in the body."""
    problem = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = http.post(url, json=question) if question is not None else http.get(url, params=params)
            if r.status_code == 200:
                return r.text
            if r.status_code == 404 and missing is not None:
                return missing
            problem = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code != 429 and r.status_code < 500:
                break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"{what} at {httpx.URL(url).host} did not answer: {problem}")
