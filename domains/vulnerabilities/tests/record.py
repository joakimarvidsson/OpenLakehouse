"""Record what the tests and the test service answer with: real records of the NVD, CISA, EPSS and CWE.

    uv run python domains/vulnerabilities/tests/record.py infra/compose/fixtures/vulnerabilities.zip

Of each file, a few well-known flaws, those in attacks since the middle of 2025 and every 600th of the others. Links
and versions are cut."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
import zipfile
from xml.sax.saxutils import escape, quoteattr

from openlakehouse.config import Settings
from openlakehouse_vulnerabilities import source

KNOWN = {"CVE-2014-0160", "CVE-2017-0144", "CVE-2021-44228", "CVE-2024-3094", "CVE-2002-0367"}
URL = {n: Settings.model_fields[f"{n}_url"].default for n in ("nvd", "kev", "epss", "cwe")}


def cut(cve: dict) -> dict:
    """The record with the fields that the pipeline reads."""
    keep = ("id", "sourceIdentifier", "published", "lastModified", "vulnStatus", "weaknesses", "metrics")
    out = {k: cve[k] for k in keep if k in cve}
    out["descriptions"] = [{**d, "value": d["value"][:400]} for d in cve["descriptions"] if d["lang"] == "en"]
    out["references"] = [{"tags": r["tags"]} for r in cve["references"] if r.get("tags")][:6]
    out["affected"] = [
        {"affectedData": [{k: p.get(k) for k in ("vendor", "product")} for p in a["affectedData"][:8]]}
        for a in cve.get("affected", [])
    ]
    out["configurations"] = [
        {
            "nodes": [
                {"cpeMatch": [{k: m[k] for k in ("vulnerable", "criteria")} for m in n["cpeMatch"][:6]]}
                for n in c["nodes"][:3]
            ]
        }
        for c in cve.get("configurations", [])[:4]
    ]
    return out


def main(target: str) -> None:
    files: dict[str, str] = {}
    with source.client() as http:
        attacks = source.ask(http, URL["kev"], source.KEV).json()
        recent = {r["cveID"] for r in attacks["vulnerabilities"] if r["dateAdded"] >= "2025-07"}
        there: set[str] = set()
        for year in range(source.FIRST_YEAR, dt.date.today().year + 1):
            with source.download(http, URL["nvd"], year, source.version(http, URL["nvd"], year)) as packed:
                found = [
                    cut(r)
                    for i, r in enumerate(source.records(packed, year))
                    if r["id"] in KNOWN | recent or i % 600 == 0
                ]
            there |= {r["id"] for r in found}
            head = {"format": "NVD_CVE", "version": "2.0"}
            files[f"nvd/{year}.json"] = json.dumps({**head, "vulnerabilities": [{"cve": r} for r in found]})
        day, likely = source.likely(http, URL["epss"])
        kinds = source.weaknesses(http, URL["cwe"])
    rows = [r for r in attacks["vulnerabilities"] if r["cveID"] in there]
    files["kev.json"] = json.dumps({**attacks, "count": len(rows), "vulnerabilities": rows})
    out = io.StringIO()
    out.write(f"#model_version:recorded,score_date:{day}T12:00:00Z\n")
    table = csv.writer(out, lineterminator="\n")
    table.writerow(("cve", "epss", "percentile"))
    table.writerows((r["cve_id"], r["epss"], r["percentile"]) for r in likely if r["cve_id"] in there)
    files["epss.csv"] = out.getvalue()
    files["cwe.xml"] = "<Weakness_Catalog xmlns='http://cwe.mitre.org/cwe-8'><!-- CWE, copyright MITRE -->" + (
        "".join(
            f"<Weakness ID={quoteattr(k['cwe_id'][4:])} Name={quoteattr(k['name'])}><Description>"
            f"{escape((k['description'] or '')[:200])}</Description>"
            + (
                f"<Related_Weakness Nature='ChildOf' CWE_ID={quoteattr(k['part_of'][4:])} View_ID='1000' "
                "Ordinal='Primary'/>"
                if k["part_of"]
                else ""
            )
            + "</Weakness>"
            for k in kinds
        )
        + "</Weakness_Catalog>"
    )
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, text in files.items():
            z.writestr(zipfile.ZipInfo(name, (2026, 12, 27, 0, 0, 0)), text, zipfile.ZIP_DEFLATED)
    print(len(there), "flaws,", len(rows), "used in attacks")


if __name__ == "__main__":
    main(sys.argv[1])
