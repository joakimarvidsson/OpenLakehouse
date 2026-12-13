"""Connecting from a notebook running on the platform's notebook server (ADR-0019).

``connect()`` returns a :class:`Client` that acts as the user who is running the notebook:

* headless runs (``POST /api/notebooks/{project}/{name}/run``): the runner hands the caller's short-lived
  notebook token to the process (``set_token``), never through the environment;
* interactive marimo sessions: the notebook token of the user whose browser triggered the execution, read
  from the request marimo attaches to every run (the ``olh_nb`` cookie set when the user opened the
  notebook from the workspace);
* elsewhere (scripts, tests): ``OLH_TOKEN`` / ``OLH_TOKEN_FILE``.

The notebook server holds no platform credentials, so there is no fallback to a service identity.
"""

from __future__ import annotations

import os

from .client import Client, _token_from_env

COOKIE = "olh_nb"

_token: str | None = None


def set_token(token: str | None) -> None:
    """Set the token for this process (used by the headless notebook runner)."""
    global _token
    _token = token or None


def _request_token() -> str | None:
    try:
        import marimo as mo
    except ImportError:
        return None
    try:
        req = mo.app_meta().request
    except Exception:  # noqa: BLE001 — not inside a marimo kernel
        return None
    if req is None:
        return None
    return (req.cookies or {}).get(COOKIE) or None


def current_token() -> str | None:
    return _token or _request_token() or _token_from_env()


def connect(base_url: str | None = None, timeout: float = 300.0) -> Client:
    """A client authenticated as the user running this notebook."""
    token = current_token()
    if not token:
        raise RuntimeError(
            "No OpenLakehouse session in this notebook: open it from the workspace (Notebooks page) or set OLH_TOKEN"
        )
    return Client(base_url or os.environ.get("OLH_URL"), token=token, timeout=timeout)
