"""REST API extraction with dlt's ``rest_api`` source (paginators, data selectors, auth)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from openlakehouse.connections import ResolvedConnection

from .params import build_paginator


def auth_for(conn: ResolvedConnection | None) -> Any:
    """dlt auth object for an http connection (secret stays in memory only)."""
    if conn is None:
        return None
    from dlt.sources.helpers.rest_client.auth import APIKeyAuth, BearerTokenAuth, HttpBasicAuth

    a = conn.config.get("auth", {})
    kind = a.get("type", "none")
    if kind == "bearer":
        return BearerTokenAuth(token=conn.secret)
    if kind == "api_key":
        return APIKeyAuth(name=a["name"], api_key=conn.secret, location=a.get("location", "header"))
    if kind == "basic":
        return HttpBasicAuth(username=a["username"], password=conn.secret)
    return None


def rest_config(
    base_url: str,
    path: str,
    *,
    headers: dict[str, str],
    auth: Any,
    params: dict[str, Any],
    records: str | None,
    paginator: Any,
) -> dict[str, Any]:
    client: dict[str, Any] = {"base_url": base_url.rstrip("/") + "/"}
    if headers:
        client["headers"] = headers
    if auth is not None:
        client["auth"] = auth
    endpoint: dict[str, Any] = {"path": path.lstrip("/"), "params": params}
    if records:
        endpoint["data_selector"] = records
    if paginator is not None:
        endpoint["paginator"] = paginator
    return {"client": client, "resources": [{"name": "records", "endpoint": endpoint}]}


def source_uri(base_url: str, path: str) -> str:
    p = urlsplit(base_url.rstrip("/") + "/" + path.lstrip("/"))
    return f"{p.scheme}://{p.netloc}{p.path}"


def extract(cfg: dict[str, Any], max_pages: int) -> list[dict[str, Any]]:
    from dlt.sources.rest_api import rest_api_source

    resource = rest_api_source(cfg).resources["records"].add_limit(max_pages)
    out: list[dict[str, Any]] = []
    for item in resource:
        if isinstance(item, list):
            out.extend(item)
        else:
            out.append(item)
    return out


def paginator_for(style: str, opts: dict[str, Any]) -> Any:
    return build_paginator(style, opts)
