"""Documents as rows, found by meaning (ADR-0100 and ADR-0099), on the running stack."""

from __future__ import annotations

import os
import struct
import zlib

import pytest

PDF = b"""%PDF-1.4
1 0 obj
<< /Type /Catalog /Pages 2 0 R >>
endobj
2 0 obj
<< /Type /Pages /Kids [4 0 R] /Count 1 >>
endobj
3 0 obj
<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>
endobj
4 0 obj
<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>
endobj
5 0 obj
<< /Length 66 >>
stream
BT /F1 12 Tf 72 720 Td (Goods can be returned within 45 days.) Tj ET
endstream
endobj
trailer
<< /Size 6 /Root 1 0 R >>
startxref
0
%%EOF
"""


def picture(side: int = 80) -> bytes:
    """A white PNG."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)
    data = zlib.compress((b"\0" + b"\xff" * side) * side)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", data) + chunk(b"IEND", b"")


def test_a_picture_is_read_by_the_model(users, suffix):  # ADR-0101
    if not os.environ.get("OLH_ASSISTANT_OCR_MODEL"):
        pytest.skip("no text recognition for this stack")
    eng, ns = users["engineer"], f"brz_e2e_scans_{suffix}"
    files = {"file": ("invoice.png", picture())}
    path = eng.c.post("/files/landing", files=files, data={"folder": f"e2e_scans_{suffix}"}).json()["path"]
    params = {"source": path, "target_namespace": ns, "target_table": "scans", "searchable": True}
    try:
        eng.assert_succeeded(eng.ok("POST", "/pipelines/ingest_file/runs", json={"params": params})["id"])
        sql = f"SELECT file, text FROM lakehouse.{ns}.scans"
        rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": sql})["rows"]
        assert rows == [[path, "Invoice 4711 was paid in May."]]
        found = users["analyst"].ok("GET", f"/catalog/tables/{ns}/scans/search", params={"q": "which invoice was paid"})
        assert found["rows"][0][1] == "Invoice 4711 was paid in May."
    finally:
        for t in ("scans", "scans_search"):
            eng.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS lakehouse.{ns}.{t}"})


def test_the_assistant_proposes_loading_an_uploaded_file(users, suffix):  # ADR-0102
    if not os.environ.get("OLH_ASSISTANT_URL"):
        pytest.skip("no model for this stack")
    eng, ns = users["engineer"], f"brz_e2e_load_{suffix}"
    files = {"file": ("stores.csv", b"id,city\n1,Oslo\n2,Lund\n")}
    path = eng.c.post("/files/landing", files=files, data={"folder": f"e2e_load_{suffix}"}).json()["path"]
    ask = {"messages": [{"role": "user", "content": f"Load the file {path} into {ns}.stores"}]}
    try:
        out = eng.ok("POST", "/assistant/agent", json=ask)
        assert [p["kind"] for p in out["proposals"]] == ["pipeline_run"], out
        proposal = out["proposals"][0]
        assert proposal["pipeline"] == "ingest_file" and proposal["params"]["source"] == path
        assert proposal["reason"] == f"Load 1 file (stores.csv) into a new table {ns}.stores."
        run = eng.ok("POST", "/pipelines/ingest_file/runs", json={"params": proposal["params"]})
        assert eng.assert_succeeded(run["id"])["steps"][0]["rows_out"] == 2
        again = eng.ok("POST", "/assistant/agent", json=ask)["proposals"][0]
        assert "added to its rows" in again["reason"]
        assert users["analyst"].ok("POST", "/assistant/agent", json=ask)["proposals"] == []
        ask["messages"][0]["content"] += " and every new one"
        trigger = eng.ok("POST", "/assistant/agent", json=ask)["proposals"][1]
        body = {k: trigger[k] for k in ("name", "pipeline", "watch_path", "params")}
        assert trigger["kind"] == "schedule" and trigger["watch_path"] == f"landing/e2e_load_{suffix}/*.csv"
        schedule = eng.ok("POST", "/schedules", json={**body, "name": f"e2e load {suffix}", "enabled": False})
        assert schedule["trigger_type"] == "file"
        assert eng.c.delete(f"/schedules/{schedule['id']}").status_code < 300
    finally:
        eng.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS lakehouse.{ns}.stores"})


def test_documents_are_loaded_and_found(users, suffix):
    eng, ana, ns = users["engineer"], users["analyst"], f"brz_e2e_docs_{suffix}"

    def upload(name: str, data: bytes) -> str:
        r = eng.c.post("/files/landing", files={"file": (name, data)}, data={"folder": f"e2e_docs_{suffix}"})
        assert r.status_code == 201, r.text
        return r.json()["path"]

    def load(source: str) -> dict:
        params = {"source": source, "format": "document", "target_namespace": ns, "target_table": "passages"}
        return eng.assert_succeeded(eng.ok("POST", "/pipelines/ingest_file/runs", json={"params": params})["id"])

    pdf = upload("terms.pdf", PDF)
    upload("hours.md", b"# Opening hours\n\nThe shop is open from nine to five.\n")
    upload("broken.docx", b"not a document")
    assert eng.c.post("/files/landing", files={"file": ("a.exe", b"x")}).status_code == 422
    try:
        run = load(f"landing/e2e_docs_{suffix}/*")
        assert run["steps"][0]["rows_out"] == 2 and "1 document(s) skipped" in run["steps"][0]["message"]
        assert load(pdf)["steps"][0]["message"] == "1 document(s) unchanged"
        sql = f"SELECT file, page, title, text FROM lakehouse.{ns}.passages ORDER BY file DESC"
        assert ana.ok("POST", "/sql/execute", json={"sql": sql})["rows"] == [
            [pdf, 1, None, "Goods can be returned within 45 days."],
            [
                pdf.replace("terms.pdf", "hours.md"),
                None,
                "Opening hours",
                "# Opening hours\nThe shop is open from nine to five.",
            ],
        ]
        if not os.environ.get("OLH_ASSISTANT_URL"):
            pytest.skip("no model for this stack: the search was not tried")
        params = {"source": f"{ns}.passages", "key": "passage_id", "columns": "text", "task": "embed"}
        eng.assert_succeeded(eng.ok("POST", "/pipelines/ai_columns/runs", json={"params": params})["id"])
        question = {"q": "when can goods be returned", "limit": 1}
        found = ana.ok("GET", f"/catalog/tables/{ns}/passages/search", params=question)
        row = dict(zip(found["columns"], found["rows"][0], strict=True))
        assert (row["file"], row["page"], row["text"]) == (pdf, 1, "Goods can be returned within 45 days.")
    finally:
        for t in ("passages", "passages_search"):
            eng.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS lakehouse.{ns}.{t}"})
