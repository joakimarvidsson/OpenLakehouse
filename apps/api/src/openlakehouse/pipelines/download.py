"""Read text from a public web service: waits and tries again when the service is busy, and says what went wrong."""

from __future__ import annotations

import time

import httpx

ATTEMPTS = 4


class SourceError(RuntimeError):
    """The service did not answer with data in the format that the pipeline knows."""


def client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(120, connect=15), transport=transport)


def get_text(http: httpx.Client, url: str, params: dict[str, str], what: str, wait_s: float = 1.0) -> str:
    """The body of the answer. ``what`` names the service in the message of an error."""
    problem = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = http.get(url, params=params)
            if r.status_code == 200:
                return r.text
            problem = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code != 429 and r.status_code < 500:
                break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"{what} at {httpx.URL(url).host} did not answer: {problem}")
