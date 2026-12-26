"""Documents as rows (ADR-0100)."""

import base64
import io
import json
import os
import subprocess
import sys
import zipfile

import pytest
from openlakehouse_connectors import documents, read_document
from openlakehouse_connectors.pipelines import ConnectorError, ingest_file
from PIL import Image
from pyarrow import fs

STEP = ingest_file.steps[0].fn
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="urn:p"'


def make_pdf(*pages: str) -> bytes:
    """A small PDF with one line of text on each page."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        font = "/Resources << /Font << /F1 3 0 R >> >>"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] {font} /Contents {5 + 2 * i} 0 R >>")
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    xref = "".join(f"{o:010d} 00000 n \n" for o in offsets)
    size = len(objs) + 1
    tail = (
        f"xref\n0 {size}\n0000000000 65535 f \n{xref}trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(out)}\n"
    )
    return out + f"{tail}%%EOF\n".encode()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    root = tmp_path / "s3"
    path = root / "lakehouse" / "landing" / "docs"
    path.mkdir(parents=True)
    monkeypatch.setattr(
        "openlakehouse.landing.platform_s3", lambda: fs.SubTreeFileSystem(str(root), fs.LocalFileSystem())
    )
    return path


def load(make_ctx, catalog, source, **more):
    given = {"target_namespace": "brz_docs", "target_table": "passages", "source": source, **more}
    ctx = make_ctx(ingest_file.resolve_params(given))
    out = STEP(ctx)
    rows = catalog.load_table("brz_docs.passages").scan().to_arrow().to_pylist()
    return out, sorted(rows, key=lambda r: (r["file"], r["page"] or 0, r["passage"])), ctx


def test_every_kind_becomes_passages_with_file_and_page(make_ctx, catalog, folder):
    (folder / "a.pdf").write_bytes(make_pdf("Return goods within 30 days.", "We pay the postage."))
    with zipfile.ZipFile(folder / "b.docx", "w") as z:
        cell = "<w:tc><w:p><w:r><w:t>{}</w:t></w:r></w:p></w:tc>"
        row = f"<w:tbl><w:tr>{cell.format('Pen')}{cell.format('4 EUR')}</w:tr></w:tbl>"
        body = f"<w:p><w:r><w:t>Price</w:t></w:r><w:r><w:t> list</w:t></w:r></w:p>{row}"
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
        dc = 'xmlns:dc="http://purl.org/dc/elements/1.1/"'
        z.writestr("docProps/core.xml", f"<c {dc}><dc:title>Prices 2026</dc:title></c>")
    with zipfile.ZipFile(folder / "c.pptx", "w") as z:
        for n, text in ((10, "Last slide"), (2, "First slide")):
            slide = f"<p:sld {A}><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>"
            z.writestr(f"ppt/slides/slide{n}.xml", slide)
    page = "<title>Help</title><script>var x = 1</script><h1>Opening hours</h1><p>Nine\n to five &amp; Saturdays</p>"
    (folder / "d.html").write_text(page)
    (folder / "e.md").write_text("# House rules\n\nNo smoking.\n")
    (folder / "f.txt").write_bytes("Café".encode("cp1252"))

    out, rows, ctx = load(make_ctx, catalog, "landing/docs/*", format="document")
    got = [(r["file"][-5:], r["title"], r["page"], r["text"]) for r in rows]
    assert got == [
        ("a.pdf", None, 1, "Return goods within 30 days."),
        ("a.pdf", None, 2, "We pay the postage."),
        (".docx", "Prices 2026", None, "Price list\nPen | 4 EUR"),
        (".pptx", None, 2, "First slide"),
        (".pptx", None, 10, "Last slide"),
        (".html", "Help", None, "Opening hours\nNine to five & Saturdays"),
        ("/e.md", "House rules", None, "# House rules\nNo smoking."),
        ("f.txt", None, None, "Café"),
    ]
    assert rows[0]["file"] == "landing/docs/a.pdf" and len({r["passage_id"] for r in rows}) == 8
    assert out.rows_out == 8 and all(c["passed"] for c in ctx.checks if "documents" in c["check"])


def test_a_document_that_is_loaded_again_is_replaced(make_ctx, catalog, folder):
    (folder / "a.pdf").write_bytes(make_pdf("One.", "Two."))
    (folder / "b.txt").write_text("Other.")
    load(make_ctx, catalog, "landing/docs/a.pdf")
    _, before, _ = load(make_ctx, catalog, "landing/docs/b.txt")
    assert [r["text"] for r in before] == ["One.", "Two.", "Other."]
    (folder / "a.pdf").write_bytes(make_pdf("One, changed."))
    _, after, _ = load(make_ctx, catalog, "landing/docs/a.pdf")
    assert [r["text"] for r in after] == ["One, changed.", "Other."]
    assert after[0]["passage_id"] == before[0]["passage_id"]  # so a search index only reads what changed


def test_a_document_that_did_not_change_is_not_read_again(make_ctx, catalog, folder, monkeypatch):
    from openlakehouse import llm

    (folder / "a.txt").write_text("One.")
    (folder / "b.txt").write_text("Two.")
    load(make_ctx, catalog, "landing/docs/*.txt")
    read = []
    real = documents.table
    monkeypatch.setattr(documents, "table", lambda name, *a: read.append(name[-5:]) or real(name, *a))
    out, rows, _ = load(make_ctx, catalog, "landing/docs/*.txt")
    assert read == [] and out.message == "2 document(s) unchanged" and len(rows) == 2
    (folder / "b.txt").write_text("Two, changed.")
    out, rows, _ = load(make_ctx, catalog, "landing/docs/*.txt")
    assert read == ["b.txt"] and [r["text"] for r in rows] == ["One.", "Two, changed."]
    assert "1 document(s) unchanged" in out.message
    monkeypatch.setattr(llm, "ocr_configured", lambda: True)
    monkeypatch.setattr(documents.get_settings(), "assistant_ocr_model", "m")  # it may find more
    load(make_ctx, catalog, "landing/docs/a.txt")
    assert read == ["b.txt", "a.txt"]
    load(make_ctx, catalog, "landing/docs/a.txt", mode="replace")  # what is replaced has to be read
    assert read == ["b.txt", "a.txt", "a.txt"]


def test_what_cannot_be_read_is_skipped_and_named(make_ctx, catalog, folder):
    (folder / "good.txt").write_text("Fine.")
    (folder / "broken.docx").write_bytes(b"not a zip file")
    (folder / "scan.pdf").write_bytes(make_pdf(""))
    (folder / "photo.gif").write_bytes(b"x")
    out, rows, ctx = load(make_ctx, catalog, "landing/docs/*", format="document")
    assert [r["text"] for r in rows] == ["Fine."] and "3 document(s) skipped" in out.message
    warnings = "\n".join(m for level, m in ctx.logs if level == "WARN")
    for reason in ("broken.docx: it is not a valid file", "scan.pdf: there is no text", "photo.gif: it is not one of"):
        assert reason in warnings
    with pytest.raises(ConnectorError, match="no document could be read.*no text in it"):
        load(make_ctx, catalog, "landing/docs/scan.pdf")
    with pytest.raises(ValueError, match="documents need no merge"):
        load(make_ctx, catalog, "landing/docs/good.txt", mode="merge", merge_keys="file")


def test_documents_do_not_go_into_a_table_of_something_else(make_ctx, catalog, folder):
    (folder / "a.csv").write_text("id\n1\n")
    (folder / "b.txt").write_text("Text.")
    target = {"target_namespace": "brz_docs", "target_table": "other"}
    STEP(make_ctx(ingest_file.resolve_params({**target, "source": "landing/docs/a.csv"})))
    with pytest.raises(ConnectorError, match="has no column file"):
        STEP(make_ctx(ingest_file.resolve_params({**target, "source": "landing/docs/b.txt"})))


def test_passages_keep_paragraphs_whole():
    paragraphs = [f"{i} " + "word " * 100 for i in range(6)]
    parts = documents.split("\n\n".join(paragraphs))
    assert [p.count("\n") + 1 for p in parts] == [2, 2, 2] and all(len(p) <= documents.PASSAGE for p in parts)
    sentences = documents.split("This is a sentence. " * 200)
    assert len(sentences) > 2 and all(p.endswith(".") and len(p) <= documents.PASSAGE for p in sentences)
    assert "".join(documents.split("x" * 4000)).replace("\n", "") == "x" * 4000
    assert documents.split(" \n\n \x00") == []


def test_the_reader_has_limits_and_no_credentials(tmp_path, monkeypatch):
    seen = {}
    real = subprocess.run

    def run(cmd, **kw):
        seen.update(kw)
        return real(cmd, **kw)

    monkeypatch.setattr(documents.subprocess, "run", run)
    (tmp_path / "a.txt").write_text("Text")
    assert documents.parse(tmp_path / "a.txt", "text") == (None, [(None, "Text")], {})
    assert seen["env"] == {} and os.environ["OLH_S3_ROOT_PASSWORD"]

    code = (
        "import sys; from openlakehouse_connectors import read_document as r; r.MEMORY = 300 * 1024**2; r.limit()\n"
        "try: bytearray(10**9)\nexcept MemoryError: print('memory')\n"
        f"try: open({str(tmp_path / 'new')!r}, 'w').write('x' * 10)\nexcept OSError: print('file')"
    )
    done = real([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.stdout.split()[:1] == ["memory"], done.stderr
    assert not (tmp_path / "new").exists() or (tmp_path / "new").stat().st_size == 0


@pytest.mark.parametrize("stdout", [b"", b'{"title": nu'])
def test_a_reader_that_dies_is_a_clean_error(tmp_path, monkeypatch, stdout):
    done = subprocess.CompletedProcess([], -9, stdout, b"")
    monkeypatch.setattr(documents.subprocess, "run", lambda *a, **k: done)
    with pytest.raises(documents.DocumentError, match="too much time or memory"):
        documents.parse(tmp_path / "x.pdf", "pdf")


def test_password_and_size_are_named(tmp_path, monkeypatch):
    from pypdf import PdfReader, PdfWriter

    (tmp_path / "a.pdf").write_bytes(make_pdf("Hidden."))
    writer = PdfWriter(clone_from=PdfReader(tmp_path / "a.pdf"))
    writer.encrypt("pw", algorithm="RC4-128")
    writer.write(tmp_path / "b.pdf")
    assert "password" in json.dumps(read_document.read("pdf", tmp_path / "b.pdf"))
    monkeypatch.setattr(read_document, "MAX_CHARS", 3)
    assert "more than" in read_document.read("pdf", tmp_path / "a.pdf")["error"]


def test_one_load_makes_documents_searchable(make_ctx, catalog, folder, monkeypatch):
    import duckdb
    from openlakehouse import llm

    given = {"target_namespace": "brz_docs", "target_table": "passages", "source": "landing/docs/a.txt"}
    (folder / "a.txt").write_text("Goods can be returned.")
    with pytest.raises(ValueError, match="needs the local model"):
        ingest_file.resolve_params({**given, "searchable": True})
    seen = []
    monkeypatch.setattr(llm, "embedding_configured", lambda: True)
    monkeypatch.setattr(llm, "embed", lambda texts: seen.extend(texts) or [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr("openlakehouse.lakehouse.restricted.names", lambda: set())
    with pytest.raises(ValueError, match="searchable is for documents"):
        ingest_file.resolve_params({**given, "source": "landing/docs/a.csv", "searchable": True})

    def sql(query):
        con = duckdb.connect()
        con.execute("ATTACH ':memory:' AS lakehouse; CREATE SCHEMA lakehouse.brz_docs")
        for t in ("passages", "passages_search"):
            if catalog.table_exists(f"brz_docs.{t}"):
                rows = catalog.load_table(f"brz_docs.{t}").scan().to_arrow()  # noqa: F841 - read by DuckDB
                con.execute(f"CREATE TABLE lakehouse.brz_docs.{t} AS SELECT * FROM rows")
        return con.execute(query).to_arrow_table()

    def run():
        ctx = make_ctx(ingest_file.resolve_params({**given, "searchable": True}))
        ctx.sql = sql
        return STEP(ctx).message

    assert "1 passages made searchable" in run() and seen == ["Goods can be returned."]
    assert "0 passages made searchable" in run()  # nothing changed, so nothing to read
    assert catalog.load_table("brz_docs.passages_search").scan().to_arrow().num_rows == 1


# ------------------------------------------------------------------ scans (ADR-0101)


@pytest.fixture
def reader(monkeypatch):
    """Text recognition that answers with the size of the picture, and how often it was asked."""
    from openlakehouse import llm

    asked = []

    def read(jpeg):
        size = Image.open(io.BytesIO(jpeg)).size
        asked.append(size)
        return f"Read {size[0]}x{size[1]}"

    monkeypatch.setattr(llm, "ocr_configured", lambda: True)
    monkeypatch.setattr(llm, "read_picture", read)
    return asked


def scanned(path, *sizes, mode="L"):
    first, *rest = [Image.effect_noise(s, 50).convert(mode) for s in sizes]
    first.save(path, save_all=True, append_images=rest)


def test_scanned_pages_and_pictures_are_read_by_the_model(make_ctx, catalog, folder, reader):
    from pypdf import PdfReader, PdfWriter

    scanned(folder / "scan.pdf", (300, 400), (400, 300))
    writer = PdfWriter()
    (folder / "x.pdf").write_bytes(make_pdf("This page has a text layer of its own."))
    writer.append(PdfReader(folder / "x.pdf"))
    writer.append(PdfReader(folder / "scan.pdf"))
    writer.pages[1].rotate(90)
    writer.write(folder / "a.pdf")
    (folder / "x.pdf").unlink()
    (folder / "scan.pdf").unlink()
    scanned(folder / "b.tiff", (200, 100), (100, 200))
    Image.new("RGBA", (3600, 1800)).save(folder / "c.png")
    _, rows, ctx = load(make_ctx, catalog, "landing/docs/*", format="document")
    assert [(r["file"][-6:], r["page"], r["text"]) for r in rows] == [
        ("/a.pdf", 1, "This page has a text layer of its own."),
        ("/a.pdf", 2, "Read 400x300"),  # turned
        ("/a.pdf", 3, "Read 400x300"),
        ("b.tiff", 1, "Read 200x100"),
        ("b.tiff", 2, "Read 100x200"),
        ("/c.png", None, "Read 1800x900"),
    ]
    assert len(reader) == 5 and "a.pdf: the model reads scanned page 1 of 2" in ctx.logs[0][1]


def test_scans_need_text_recognition(make_ctx, catalog, folder):
    scanned(folder / "scan.pdf", (300, 400))
    with pytest.raises(ConnectorError, match="no text in it but scans; ./olh assistant scans on"):
        load(make_ctx, catalog, "landing/docs/scan.pdf")
    (folder / "fake.png").write_bytes(b"GIF89a")
    with pytest.raises(ConnectorError, match="not a valid file"):
        load(make_ctx, catalog, "landing/docs/fake.png")


def test_a_page_in_strips_is_put_together_and_long_scans_are_refused(tmp_path, monkeypatch):
    class Page:
        rotation = 0
        images = [type("I", (), {"image": Image.new("L", (300, h))}) for h in (100, 150)]

    picture = read_document._scan(Page())
    assert Image.open(io.BytesIO(base64.b64decode(picture))).size == (300, 250)
    Page.images = []
    assert read_document._scan(Page()) is None
    monkeypatch.setattr(read_document, "MAX_SCANS", 1)
    for name, kind in (("a.pdf", "pdf"), ("a.tiff", "image")):
        scanned(tmp_path / name, (100, 100), (100, 100))
        assert "more than 1 scanned pages" in read_document.read(kind, tmp_path / name)["error"]
