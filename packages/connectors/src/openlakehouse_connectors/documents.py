"""Documents as rows (ADR-0100): PDF, Word, PowerPoint, HTML, Markdown and text files, one passage per row.

A passage is some whole paragraphs, short enough to be found by meaning (ADR-0099) and to be read by a small model.
The file is parsed in a process of its own, see ``read_document``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pyarrow as pa

KINDS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".pptx": "pptx",
    ".html": "html",
    ".htm": "html",
    ".md": "text",
    ".txt": "text",
}
PASSAGE = 1500  # characters
TIMEOUT_S = 600
SCHEMA = pa.schema(
    [
        pa.field("passage_id", pa.string()),
        pa.field("file", pa.string()),
        pa.field("title", pa.string()),
        pa.field("page", pa.int32()),
        pa.field("passage", pa.int32()),
        pa.field("text", pa.string()),
    ]
)


class DocumentError(ValueError):
    """The document cannot be read. The message is for the user."""


def kind_of(name: str) -> str | None:
    return KINDS.get(os.path.splitext(name.lower())[1])


def parse(path: Path, kind: str) -> tuple[str | None, list[tuple[int | None, str]]]:
    """Title and pages of a document. Raises ``DocumentError``."""
    cmd = [sys.executable, "-I", "-m", "openlakehouse_connectors.read_document", kind, str(path)]
    try:
        # No environment: the parser must not hold the platform's credentials.
        done = subprocess.run(cmd, capture_output=True, env={}, timeout=TIMEOUT_S, check=False)  # noqa: S603
    except subprocess.TimeoutExpired:
        raise DocumentError("it takes too long to read") from None
    try:
        found = json.loads(done.stdout)
    except ValueError:
        raise DocumentError("it takes too much time or memory to read") from None
    if "error" in found:
        raise DocumentError(found["error"])
    return found["title"], [(p, t) for p, t in found["pages"]]


def _pieces(text: str, size: int) -> list[str]:
    """Paragraphs; what is too long is cut at the end of a line, a sentence or a word, in that order."""
    out = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    for cut in (r"\n", r"(?<=[.!?])\s+", r"\s+"):
        out = [x for p in out for x in ([p] if len(p) <= size else re.split(cut, p))]
    return [p[i : i + size] for p in out for i in range(0, len(p), size)]


def split(text: str, size: int = PASSAGE) -> list[str]:
    """Passages of at most ``size`` characters."""
    text = re.sub(r"[ \t\u00a0]+", " ", text.replace("\r\n", "\n").replace("\x00", ""))
    out: list[str] = []
    for piece in (p.strip() for p in _pieces(text, size)):
        if out and len(out[-1]) + len(piece) + 1 <= size:
            out[-1] += "\n" + piece
        elif piece:
            out.append(piece)
    return out


def table(file: str, path: Path, kind: str) -> pa.Table:
    """The passages of one document. Raises ``DocumentError``, also when there is no text in it."""
    title, pages = parse(path, kind)
    rows = []
    for page, text in pages:
        for n, passage in enumerate(split(text), 1):
            key = hashlib.sha256(json.dumps([file, page, n]).encode()).hexdigest()[:20]
            rows.append({"passage_id": key, "file": file, "title": title, "page": page, "passage": n, "text": passage})
    if not rows:
        raise DocumentError("there is no text in it; a scan needs text recognition first")
    return pa.Table.from_pylist(rows, schema=SCHEMA)
