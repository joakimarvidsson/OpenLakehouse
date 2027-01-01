"""Load the publicly known security flaws. All four sources are free and need no key.

* **NVD** (US government): every flaw with a CVE number, one file for each year of the numbers. The file of 2026 has
  700 MB of text, so its records are read one by one.
* **KEV** (US government, CC0): the flaws that are used in attacks.
* **EPSS** (FIRST and Empirical Security, free with credit): how likely an attack is in the next 30 days.
* **CWE** (MITRE, free with its copyright notice): the names of the kinds of mistakes."""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import tempfile
import zipfile
from collections.abc import Iterator
from typing import IO, Any
from xml.etree import ElementTree

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client

NVD, KEV, EPSS, CWE = "The NVD", "CISA", "EPSS", "CWE"
FIRST_YEAR = 2002  # Its file has the numbers of the years before, too.
CHUNK = 4_000_000
SCORES = ("cvssMetricV31", "cvssMetricV30", "cvssMetricV40", "cvssMetricV2")  # The first one that is there counts.
# CVSS 2 has other names for the same questions.
OLD_LOGIN = {"NONE": "NONE", "SINGLE": "LOW", "MULTIPLE": "HIGH"}


class Missing(SourceError):
    """The source does not have the file of this year."""


def version(http: httpx.Client, url: str, year: int, wait_s: float = 1.0) -> str:
    """The checksum of the file of a year, which says if it changed."""
    r = ask(http, f"{url}/nvdcve-2.0-{year}.meta", NVD, wait_s, (200, 404))
    if r.status_code == 404:
        raise Missing(f"{NVD} has no file for {year}")
    text = r.text
    found = dict(line.split(":", 1) for line in text.split() if ":" in line).get("sha256", "")
    if len(found) != 64:
        raise SourceError(f"{NVD} gives no checksum for {year}")
    return found.lower()


def download(http: httpx.Client, url: str, year: int, checksum: str, wait_s: float = 1.0) -> IO[bytes]:
    """The file of a year, unpacked record by record later. A file that is not whole stops the run."""
    body = ask(http, f"{url}/nvdcve-2.0-{year}.json.gz", NVD, wait_s).content
    seen = hashlib.sha256()
    try:
        with gzip.open(io.BytesIO(body)) as f:
            while part := f.read(CHUNK):
                seen.update(part)
    except (OSError, EOFError) as e:
        raise SourceError(f"The file {year} of {NVD} is no archive: {e}") from e
    if seen.hexdigest() != checksum:
        raise SourceError(f"The file {year} of {NVD} is not the one of its checksum")
    out = tempfile.SpooledTemporaryFile(max_size=50_000_000)  # noqa: SIM115
    out.write(body)
    out.seek(0)
    return out


def records(packed: IO[bytes], year: int) -> Iterator[dict[str, Any]]:
    """The records of a file, one at a time, without the text of the whole file in memory."""
    decoder, text, at, end = json.JSONDecoder(), "", 0, False
    with io.TextIOWrapper(gzip.open(packed), encoding="utf-8") as f:  # type: ignore[arg-type]
        while "[" not in text:
            part = f.read(CHUNK)
            if not part:
                raise SourceError(f"The file {year} of {NVD} has no records")
            text += part
        head, text = text.split("[", 1)
        if '"NVD_CVE"' not in head or '"2.0"' not in head:
            raise SourceError(f"The file {year} of {NVD} has another format")
        while True:
            while at < len(text) and text[at] in " \r\n\t,":
                at += 1
            if at < len(text) and text[at] == "]":
                return
            try:
                found, at = decoder.raw_decode(text, at)
                yield found["cve"]
            except json.JSONDecodeError as e:
                if end:
                    raise SourceError(f"The file {year} of {NVD} is cut off") from e
                part = f.read(CHUNK)
                text, at, end = text[at:] + part, 0, not part


def _pairs(found: Iterator[tuple[str | None, str | None]]) -> list[list[str | None]]:
    return [list(p) for p in dict.fromkeys(found)]


def _cpe(cve: dict[str, Any]) -> tuple[list[list[str | None]], list[list[str | None]]]:
    """Maker and product of the first group and of all groups that the NVD names. Later groups often are systems that
    ship the same software."""
    groups = [
        [tuple(m["criteria"].split(":")[3:5]) for n in c["nodes"] for m in n["cpeMatch"] if m["vulnerable"]]
        for c in cve.get("configurations", [])
    ]
    first = next((g for g in groups if g), [])
    return _pairs(iter(first)), _pairs(p for g in groups for p in g)


def _score(metrics: dict[str, Any]) -> dict[str, Any]:
    for name in SCORES:
        if found := metrics.get(name):
            best = min(found, key=lambda m: m["type"] != "Primary")
            data = best["cvssData"]
            return {
                "score": data["baseScore"],
                "severity": data.get("baseSeverity") or best.get("baseSeverity"),
                "score_version": data["version"],
                "attack_vector": data.get("attackVector") or data.get("accessVector"),
                "login": data.get("privilegesRequired") or OLD_LOGIN.get(data.get("authentication", "")),
                "user_action": data.get("userInteraction"),
            }
    return {}


def brief(cve: dict[str, Any]) -> dict[str, Any]:
    """What the pipeline needs of a record: no translations, links or version numbers."""
    options: dict[str, str] = {}
    for s in cve["metrics"].get("ssvcV203", []):
        for o in s["ssvcData"]["options"]:
            options |= o
    main, every = _cpe(cve)
    tags = {t for r in cve.get("references", []) for t in r.get("tags", [])}
    return {
        "status": cve["vulnStatus"],
        "published": cve["published"],
        "modified": cve["lastModified"],
        "reported_by": cve.get("sourceIdentifier"),
        "description": next((d["value"] for d in cve["descriptions"] if d["lang"] == "en"), None),
        "affected": _pairs(
            (p.get("vendor"), p.get("product")) for a in cve.get("affected", []) for p in a["affectedData"]
        ),
        "named_first": main,
        "named": every,
        "weaknesses": list(dict.fromkeys(d["value"] for w in cve.get("weaknesses", []) for d in w["description"])),
        **_score(cve["metrics"]),
        "exploitation": options.get("exploitation"),
        "automatable": options.get("automatable"),
        "has_patch": "Patch" in tags,
        "has_exploit": "Exploit" in tags,
    }


def exploited(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[dict[str, Any]]:
    """The flaws that are used in attacks."""
    try:
        found = ask(http, url, KEV, wait_s).json()
        rows = found["vulnerabilities"]
        if len(rows) != found["count"] or not rows:
            raise SourceError(f"{KEV} says {found['count']} flaws are used in attacks, and the file has {len(rows)}")
        return [
            {
                "cve_id": r["cveID"],
                "maker": r["vendorProject"],
                "product": r["product"],
                "name": r["vulnerabilityName"],
                "added_on": dt.date.fromisoformat(r["dateAdded"]),
                "due_on": dt.date.fromisoformat(r["dueDate"]) if r.get("dueDate") else None,
                "required_action": r["requiredAction"],
                "is_ransomware": r["knownRansomwareCampaignUse"] == "Known",
            }
            for r in rows
        ]
    except (KeyError, ValueError, TypeError) as e:
        raise SourceError(f"The list of flaws in attacks of {KEV} has another format: {e!r}") from e


def likely(http: httpx.Client, url: str, wait_s: float = 1.0) -> tuple[dt.date, list[dict[str, Any]]]:
    """The day of the scores, and for each flaw how likely an attack is in the 30 days after it."""
    body = ask(http, url, EPSS, wait_s, follow_redirects=True).content
    try:
        lines = gzip.decompress(body).decode().splitlines()
        day = dt.date.fromisoformat(lines[0].split("score_date:")[1][:10])
        rows = [
            {"cve_id": r["cve"], "epss": float(r["epss"]), "percentile": float(r["percentile"])}
            for r in csv.DictReader(lines[1:])
        ]
    except (OSError, EOFError, LookupError, ValueError) as e:
        raise SourceError(f"The file of {EPSS} has another format: {e!r}") from e
    if not rows:
        raise SourceError(f"The file of {EPSS} has no rows")
    return day, rows


def weaknesses(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[dict[str, Any]]:
    """The kinds of mistakes, with the wider kind that each belongs to."""
    body = ask(http, url, CWE, wait_s).content
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            root = ElementTree.fromstring(z.read(z.namelist()[0]))  # noqa: S314
    except (zipfile.BadZipFile, LookupError, ElementTree.ParseError) as e:
        raise SourceError(f"The file of {CWE} is no archive with a table: {e!r}") from e
    rows = []
    for e in root.iter():
        kind = e.tag.rsplit("}", 1)[-1]
        if kind in ("Weakness", "Category"):
            text = next((c for c in e if c.tag.rsplit("}", 1)[-1] in ("Description", "Summary")), None)
            wider = next(
                (
                    c.get("CWE_ID")
                    for c in e.iter()
                    if c.get("Nature") == "ChildOf" and c.get("View_ID") == "1000" and c.get("Ordinal") == "Primary"
                ),
                None,
            )
            rows.append(
                {
                    "cwe_id": f"CWE-{e.get('ID')}",
                    "name": e.get("Name"),
                    "description": " ".join("".join(text.itertext()).split()) if text is not None else None,
                    "part_of": f"CWE-{wider}" if wider else None,
                }
            )
    if not rows:
        raise SourceError(f"The file of {CWE} has no kinds of mistakes")
    return rows


__all__ = ["FIRST_YEAR", "SourceError", "brief", "client", "download", "exploited", "likely", "records", "version"]
