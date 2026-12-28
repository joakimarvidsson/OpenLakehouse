"""Semantic catalog search (ADR-0049, ADR-0229): find tables by meaning, with a local embedding model, and by words.

Each table is described by one short text built from catalog metadata only: its name, layer, description and
column names with their descriptions. Texts are embedded with ``llm.embed``, and the vectors are kept in the control
database by the text's hash (ADR-0218), so a table is embedded again only when its metadata changes. That takes seconds
a table without a graphics card, so it happens in the background, and a search does not wait for it: tables without a
vector are found by their words. A search embeds the query and ranks the tables the caller can list in their own
catalog. The words of the query count a little as well, and they alone do it when no embedding model answers. No rows
are read.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import sys
import threading
from array import array
from collections import OrderedDict
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select

from . import llm

log = logging.getLogger(__name__)
BATCH = 32
AHEAD = 4  # texts at once in the background: the model is free again for a question after a few seconds
AT_ONCE = 8  # a search embeds that many tables itself, and leaves more to the background
KEEP = timedelta(days=180)
RRF = 60  # the usual constant of reciprocal rank fusion
LAYERS = ("gld", "slv", "brz")
RAW = re.compile(r"\b(raw|bronze|silver|brz|slv|reject\w*|quarantin\w*|source rows?)(\b|_)", re.I)
WORDS = 0.1  # how much shared words add to a similarity of 0 to 1 (measured in ADR-0229)
# Words of a question that say nothing about its subject, and are rare enough in descriptions to mislead.
FILLER = frozenset(
    "the and for how did does has have had what which who whom whose where when why was were are its this that these "
    "those with from into over last most many much more than each all any now today year month week day ago since "
    "between about per not new you your our their can could would".split()
)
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


def _remember(found: Iterable[tuple[str, list[float]]]) -> None:
    with _lock:
        _cache.update(found)
        while len(_cache) > MAX_CACHE:
            _cache.popitem(last=False)


def _recall(keys: list[str]) -> None:
    """Take vectors from the database that this process does not have yet."""
    from .db import TextVector, session_scope

    with _lock:
        unknown = [k for k in dict.fromkeys(keys) if k not in _cache]
    for i in range(0, len(unknown), 500):
        with session_scope() as db:
            rows = db.scalars(select(TextVector).where(TextVector.key.in_(unknown[i : i + 500]))).all()
            _remember([(row.key, _floats(row.vector)) for row in rows])


def _floats(packed: bytes) -> list[float]:
    out = array("f")
    out.frombytes(packed)
    if sys.byteorder == "big":
        out.byteswap()
    return out.tolist()


def _packed(vector: list[float]) -> bytes:
    out = array("f", vector)
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def _keep(found: list[tuple[str, list[float]]]) -> None:
    from .db import TextVector, session_scope

    with session_scope() as db:
        for key, vector in found:
            db.merge(TextVector(key=key, vector=_packed(vector)))
        db.commit()


def vectors(texts: list[str], keep: bool = False, patient: bool = False) -> list[list[float]]:
    """Vectors for ``texts``, embedding only those not known yet. ``keep`` saves them in the database: only for
    descriptions, never for what a person asked. With ``patient``,
    questions to the assistant go first."""
    keys = [_key(t) for t in texts]
    if keep:
        _recall(keys)
    with _lock:
        known = {k: _cache[k] for k in keys if k in _cache}
    missing = list(dict.fromkeys(t for t, k in zip(texts, keys, strict=True) if k not in known))
    batch = AHEAD if patient else BATCH
    for i in range(0, len(missing), batch):
        if patient:
            llm.wait_until_quiet()
        chunk = missing[i : i + batch]
        new = list(zip(map(_key, chunk), llm.embed(chunk), strict=True))
        known.update(new)
        _remember(new)
        if keep:
            _keep(new)
    return [known[k] for k in keys]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def tables_of(cat: Any) -> list[dict[str, Any]]:
    """Every table the catalog client lists, with the text that describes it."""
    from .lakehouse.outline import outlines

    return [
        {
            "namespace": t.namespace,
            "table": t.name,
            "comment": t.comment,
            "text": table_text(t.namespace, t.name, t.comment, [(name, doc) for name, _, doc in t.columns]),
        }
        for t in outlines(cat)
    ]


_learning = threading.Lock()


def learn(cat: Any = None) -> threading.Thread | None:
    """Embed the descriptions of all tables in the background, those that are known already excepted. Does nothing
    while it is running, or without an embedding model."""
    if not llm.embedding_configured() or not _learning.acquire(blocking=False):
        return None

    def work() -> None:
        from .lakehouse.catalog import get_catalog

        try:
            vectors([t["text"] for t in tables_of(cat or get_catalog("read"))], keep=True, patient=True)
            _forget_old()
        except Exception as e:  # noqa: BLE001 - a search finds these tables by their words
            log.warning("the descriptions of the tables could not be embedded ahead: %s", e)
        finally:
            _learning.release()

    thread = threading.Thread(target=work, name="learn-descriptions", daemon=True)
    thread.start()
    return thread


def _forget_old() -> None:
    """Descriptions change and tables go. What is still needed is embedded again, twice a year."""
    from .db import TextVector, session_scope, utcnow

    with session_scope() as db:
        db.execute(delete(TextVector).where(TextVector.created_at < utcnow() - KEEP))
        db.commit()


def _words(text: str) -> set[str]:
    found = re.findall(r"[a-z0-9]+", text.lower())
    return {w.removesuffix("s") if len(w) > 3 else w for w in found if len(w) > 2}


def _by_words(tables: list[dict[str, Any]], query: str) -> list[float]:
    """Which share of the words of the query each table has, where a rare word counts for more."""
    subject = " ".join(w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in FILLER)
    asked, there = _words(subject) or _words(query), [_words(t["text"]) for t in tables]
    weight = {w: math.log(1 + len(tables) / n) for w in asked if (n := sum(w in x for x in there))}
    total = sum(weight.values()) or 1.0
    return [sum(v for w, v in weight.items() if w in x) / total for x in there]


def search(cat: Any, query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Tables ranked by meaning and by the words they share with the query. While many tables have no vector yet nobody
    waits for them, and without an embedding model the words do it alone."""
    tables = tables_of(cat)
    if not tables:
        return []
    words = _by_words(tables, query)
    near = _nearness(cat, tables, query)
    if all(x is not None for x in near):
        score = [(x or 0.0) + WORDS * w for x, w in zip(near, words, strict=True)]
        order = sorted(range(len(tables)), key=lambda i: -score[i])
    else:
        score = words
        points = [0.0] * len(tables)
        by_meaning = sorted((i for i, x in enumerate(near) if x is not None), key=lambda i: -(near[i] or 0.0))
        by_words = sorted((i for i, x in enumerate(words) if x > 0), key=lambda i: -words[i])
        for ranking in (by_meaning, by_words):
            for rank, i in enumerate(ranking, 1):
                points[i] += 1 / (RRF + rank)
        order = sorted((i for i, x in enumerate(points) if x > 0), key=lambda i: -points[i])
    # A table that moved takes the score of its new place: the list stays in the order of its scores.
    return [
        {k: tables[i][k] for k in ("namespace", "table", "comment")} | {"score": round(score[at], 4)}
        for i, at in zip(_finished_first(tables, order[:limit], query), order[:limit], strict=True)
    ]


def _finished_first(tables: list[dict[str, Any]], order: list[int], query: str) -> list[int]:
    """The tables of one source by layer: Gold, Silver, Bronze, on the places that they have together. Otherwise raw
    rows can stand before the table that is made for the question. Not for who asks for raw rows."""
    if RAW.search(query):
        return order
    places: dict[str, list[int]] = {}
    for place, i in enumerate(order):
        layer, _, source = str(tables[i]["namespace"]).partition("_")
        if layer in LAYERS:
            places.setdefault(source, []).append(place)
    out = list(order)
    for at in places.values():
        by_layer = sorted((order[p] for p in at), key=lambda i: LAYERS.index(tables[i]["namespace"][:3]))
        for place, i in zip(at, by_layer, strict=True):
            out[place] = i
    return out


def _nearness(cat: Any, tables: list[dict[str, Any]], query: str) -> list[float | None]:
    """How near the meaning of each table is to the query. None: no vector yet, or no embedding model answers."""
    nothing: list[float | None] = [None] * len(tables)
    if not llm.embedding_configured():
        return nothing
    keys = [_key(t["text"]) for t in tables]
    _recall(keys)
    with _lock:
        known = {k: _cache[k] for k in keys if k in _cache}
    try:
        if len(set(keys)) - len(known) <= AT_ONCE:
            known = dict(zip(keys, vectors([t["text"] for t in tables], keep=True), strict=True))
        else:
            learn(cat)
        q = llm.embed([QUERY_PREFIX + query[:MAX_TEXT]])[0]
    except llm.ModelUnavailable as e:
        log.warning("tables are searched by their words alone: %s", e)
        return nothing
    return [cosine(q, known[k]) if k in known else None for k in keys]
