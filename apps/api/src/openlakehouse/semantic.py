"""Semantic catalog search (ADR-0049): find tables by meaning, with a local embedding model.

Each table is described by one short text built from catalog metadata only: its name, layer, description and
column names with their descriptions. Texts are embedded with ``llm.embed`` and cached in this process by the
text's hash, so a table is embedded again only when its metadata changes. A search embeds the query and ranks the
tables the caller can list in their own catalog by cosine similarity. No rows are read.
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections import OrderedDict
from typing import Any

from . import llm

BATCH = 32
# Instruction-aware embedding models (Qwen3-Embedding and others) retrieve better when the query says what it is
# for; documents are embedded as they are. Models without instructions just see a slightly longer query.
QUERY_PREFIX = "Instruct: Given a question about data, retrieve the lakehouse table that answers it\nQuery: "
MAX_TEXT = 2000
MAX_CACHE = 20_000

_lock = threading.Lock()
_cache: OrderedDict[str, list[float]] = OrderedDict()  # sha256(model + text) -> vector


def table_text(namespace: str, table: str, comment: str, columns: list[tuple[str, str]]) -> str:
    cols = "; ".join(f"{n}: {d}" if d else n for n, d in columns)
    head = f"{namespace}.{table}" + (f": {comment}" if comment else "")
    return f"{head}. Columns: {cols}"[:MAX_TEXT]


def _key(text: str) -> str:
    from .config import get_settings

    return hashlib.sha256(f"{get_settings().assistant_embedding_model}\n{text}".encode()).hexdigest()


def vectors(texts: list[str]) -> list[list[float]]:
    """Vectors for ``texts``, embedding only those not cached yet."""
    keys = [_key(t) for t in texts]
    with _lock:
        missing = list(dict.fromkeys(t for t, k in zip(texts, keys, strict=True) if k not in _cache))
    for i in range(0, len(missing), BATCH):
        chunk = missing[i : i + BATCH]
        out = llm.embed(chunk)
        with _lock:
            for t, v in zip(chunk, out, strict=True):
                _cache[_key(t)] = v
            while len(_cache) > MAX_CACHE:
                _cache.popitem(last=False)
    with _lock:
        return [_cache[k] for k in keys]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def tables_of(cat: Any) -> list[dict[str, Any]]:
    """Every table the catalog client lists, with the text that describes it."""
    from .lakehouse.restricted import visible_tables

    out = []
    for ns_t in cat.list_namespaces():
        ns = ".".join(ns_t)
        for t in visible_tables(cat, ns):
            name = t[-1]
            try:
                tbl = cat.load_table(f"{ns}.{name}")
            except Exception:  # noqa: BLE001,S112 - one unreadable table must not break search
                continue
            comment = tbl.metadata.properties.get("comment", "")
            cols = [(f.name, f.doc or "") for f in tbl.schema().fields]
            out.append(
                {"namespace": ns, "table": name, "comment": comment, "text": table_text(ns, name, comment, cols)}
            )
    return out


def search(cat: Any, query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Tables ranked by meaning. Raises ``llm.ModelUnavailable`` when no embedding model answers."""
    tables = tables_of(cat)
    if not tables:
        return []
    vecs = vectors([t["text"] for t in tables])
    q = llm.embed([QUERY_PREFIX + query[:MAX_TEXT]])[0]
    scored = sorted(
        ({**t, "score": round(cosine(q, v), 4)} for t, v in zip(tables, vecs, strict=True)),
        key=lambda t: -t["score"],
    )
    return [{k: t[k] for k in ("namespace", "table", "comment", "score")} for t in scored[:limit]]
