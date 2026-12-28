"""Read text from a public web service: waits and tries again when the service is busy, and says what went wrong."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

ATTEMPTS = 4
# A line of a folder as Apache shows it: the name, and when the file was written. It is a table or plain text.
_WHEN = r"\d{4}-\d\d-\d\d \d\d:\d\d"
_LINE = re.compile(rf'href="([^"/?]+)/?"[^>]*>[^<]*</a>(?:\s*</td>\s*<td[^>]*>\s*({_WHEN})?|\s+({_WHEN}))')


class SourceError(RuntimeError):
    """The service did not answer with data in the format that the pipeline knows."""


def client(transport: httpx.BaseTransport | None = None, headers: dict[str, str] | None = None) -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(120, connect=15), transport=transport, headers=headers)


def ask(
    http: httpx.Client,
    url: str,
    what: str,
    wait_s: float = 1.0,
    expected: tuple[int, ...] = (200,),
    question: dict[str, Any] | None = None,
    method: str | None = None,
    **options: Any,
) -> httpx.Response:
    """An answer with one of the ``expected`` status codes. ``what`` names the service in the message of an error. A
    ``question`` goes as JSON in the body."""
    problem = ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = http.request(method or ("GET" if question is None else "POST"), url, json=question, **options)
            if r.status_code in expected:
                return r
            problem = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code != 429 and r.status_code < 500:
                break
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(wait_s * 2**attempt)
    raise SourceError(f"{what} at {httpx.URL(url).host} did not answer: {problem}")


def get_text(
    http: httpx.Client,
    url: str,
    params: dict[str, str],
    what: str,
    wait_s: float = 1.0,
    missing: str | None = None,
    question: dict[str, Any] | None = None,
) -> str:
    """The body of the answer. ``missing`` is the answer when the service has nothing at this address (404), where that
    is no error."""
    r = ask(http, url, what, wait_s, (200,) if missing is None else (200, 404), question, params=params)
    return missing if r.status_code == 404 and missing is not None else r.text


def listing(http: httpx.Client, url: str, whose: str, wait_s: float = 1.0) -> dict[str, str]:
    """Names in a folder that a web server shows, and when each was written."""
    page = ask(http, f"{url}/", f"the list of files of {whose}", wait_s, follow_redirects=True).text
    return {name: in_table or in_text for name, in_table, in_text in _LINE.findall(page)}
