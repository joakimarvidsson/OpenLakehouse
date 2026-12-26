"""Reads the text of one document in a process of its own (ADR-0100): ``python -I -m ... <kind> <path>``.

A document comes from outside, and a crafted one can keep a parser busy or make it use all memory. So this process has
limits on time and memory, cannot write a file, and is started without the platform's environment: there is no
password in it. It prints ``{"title": ..., "pages": [[number or null, text], ...], "scans": {...}}``, or
``{"error": ...}``. A scan is a page without text. Its picture goes by its place in ``pages``, as a base64 JPEG for the
text recognition of ADR-0101.
"""

from __future__ import annotations

import base64
import io
import json
import re
import resource
import sys
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

CPU_S = 300
MEMORY = 2 * 1024**3
MAX_CHARS = 20_000_000
MAX_SCANS = 200
SIDE = 1800  # pixels: about 150 per inch on a page, enough to read small print
Pages = list[tuple[int | None, str]]
Found = tuple[str | None, Pages, dict[int, str]]


class Unreadable(ValueError):
    """The message says why, for the user."""


def limit() -> None:
    for what, most in (
        (resource.RLIMIT_CPU, CPU_S),
        (resource.RLIMIT_AS, MEMORY),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
    ):
        hard = resource.getrlimit(what)[1]
        most = most if hard == resource.RLIM_INFINITY else min(most, hard)
        resource.setrlimit(what, (most, most))


def _picture(image: Any, turn: int = 0) -> str:
    from PIL import ImageOps

    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "P"):  # on white, not on black
        from PIL import Image

        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    image = image.convert("RGB").rotate(-turn, expand=True)
    image.thumbnail((SIDE, SIDE))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return base64.b64encode(out.getvalue()).decode()


def _scan(page: Any) -> str | None:
    """The picture of a page without text: its largest one, or all if a scanner cut the page into strips."""
    from PIL import Image

    pictures = [i.image.convert("RGB") for i in page.images if i.image is not None]
    if not pictures:
        return None
    if len(pictures) > 1 and len({p.width for p in pictures}) == 1:
        whole, top = Image.new("RGB", (pictures[0].width, sum(p.height for p in pictures))), 0
        for p in pictures:
            whole.paste(p, (0, top))
            top += p.height
    else:
        whole = max(pictures, key=lambda p: p.width * p.height)
    return _picture(whole, page.rotation) if min(whole.size) >= 50 else None


def image(path: Path) -> Found:
    from PIL import Image, ImageSequence

    with Image.open(path, formats=("JPEG", "PNG", "TIFF", "WEBP")) as found:
        many = found.format == "TIFF" and getattr(found, "n_frames", 1) > 1
        scans = {}
        for i, frame in enumerate(ImageSequence.Iterator(found) if many else [found]):
            if i >= MAX_SCANS:
                raise Unreadable(f"it has more than {MAX_SCANS} scanned pages")
            scans[i] = _picture(frame)
    return None, [(i + 1 if many else None, "") for i in scans], scans


def pdf(path: Path) -> Found:
    from pypdf import PdfReader

    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise Unreadable("it is protected with a password")
    title = reader.metadata.title if reader.metadata else None
    pages: Pages = [(i, page.extract_text()) for i, page in enumerate(reader.pages, 1)]
    scans = {}
    for i, page in enumerate(reader.pages):
        if len(pages[i][1].strip()) < 20 and (picture := _scan(page)):  # a scan can carry a stamp or a page number
            if len(scans) >= MAX_SCANS:
                raise Unreadable(f"it has more than {MAX_SCANS} scanned pages")
            scans[i] = picture
    return title, pages, scans


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
TITLE = "{http://purl.org/dc/elements/1.1/}title"


def _paragraph(p: Any, ns: str) -> str:
    text = {f"{ns}t": None, f"{ns}tab": "\t", f"{ns}br": "\n"}
    return "".join((e.text or "") if text[e.tag] is None else str(text[e.tag]) for e in p.iter() if e.tag in text)


def _blocks(parent: Any, ns: str) -> list[str]:
    """Paragraphs in order. A row of a table is one line."""
    out: list[str] = []
    for e in parent:
        if e.tag == f"{ns}p":
            out.append(_paragraph(e, ns))
        elif e.tag == f"{ns}tr":
            cells = [" ".join(_blocks(c, ns)) for c in e if c.tag == f"{ns}tc"]
            out.append(" | ".join(c.strip() for c in cells))
        else:
            out += _blocks(e, ns)
    return out


def _office(path: Path) -> tuple[zipfile.ZipFile, str | None]:
    z = zipfile.ZipFile(path)
    core = "docProps/core.xml"
    return z, ElementTree.fromstring(z.read(core)).findtext(TITLE) if core in z.namelist() else None  # noqa: S314


def docx(path: Path) -> tuple[str | None, Pages]:
    z, title = _office(path)
    return title, [(None, "\n\n".join(_blocks(ElementTree.fromstring(z.read("word/document.xml")), W)))]  # noqa: S314


def pptx(path: Path) -> tuple[str | None, Pages]:
    z, title = _office(path)
    found = [(int(m[1]), n) for n in z.namelist() if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n))]
    slides = ((i, ElementTree.fromstring(z.read(n))) for i, n in sorted(found))  # noqa: S314
    return title, [(i, "\n\n".join(_blocks(slide, A))) for i, slide in slides]


class _Html(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg"})
    BLOCK = frozenset(
        "p div section article header footer main aside nav h1 h2 h3 h4 h5 h6 ul ol table blockquote pre title".split()
    )

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.title: list[str] = []
        self.skip = 0
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.skip += tag in self.SKIP
        self.in_title = tag == "title"
        self.text.append("\n\n" if tag in self.BLOCK else "\n" if tag in ("br", "li", "tr") else "")

    def handle_endtag(self, tag: str) -> None:
        self.skip = max(0, self.skip - (tag in self.SKIP))
        self.in_title = False
        self.text.append("\n\n" if tag in self.BLOCK else " | " if tag in ("td", "th") else "")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            self.text.append(re.sub(r"\s+", " ", data))


def _plain(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1252", errors="replace")


def html(path: Path) -> tuple[str | None, Pages]:
    parser = _Html()
    parser.feed(_plain(path))
    parser.close()
    return "".join(parser.title), [(None, "".join(parser.text))]


def text(path: Path) -> tuple[str | None, Pages]:
    body = _plain(path)
    heading = re.match(r"\s*#\s+(.+)", body)
    return heading[1] if heading else None, [(None, body)]


KINDS: dict[str, Any] = {"pdf": pdf, "image": image, "docx": docx, "pptx": pptx, "html": html, "text": text}


def read(kind: str, path: Path) -> dict[str, Any]:
    try:
        title, pages, *more = KINDS[kind](path)
    except Unreadable as e:
        return {"error": str(e)}
    except (MemoryError, RecursionError):
        return {"error": "it needs too much memory to read"}
    except Exception as e:  # noqa: BLE001 - whatever a parser makes of a broken file
        return {"error": f"it is not a valid file of its kind ({type(e).__name__})"}
    if sum(len(t) for _, t in pages) > MAX_CHARS:
        return {"error": f"it has more than {MAX_CHARS:,} characters"}
    return {"title": " ".join((title or "").split())[:300] or None, "pages": pages, "scans": more[0] if more else {}}


if __name__ == "__main__":
    limit()
    json.dump(read(sys.argv[1], Path(sys.argv[2])), sys.stdout)
