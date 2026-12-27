"""Record a small part of the SEC's files for end-to-end tests (ADR-0154, 0155, 0195, 0196): real rows, with other
numbers of securities, because those in the reports (CUSIP) are not free to copy, and without the names of people. It
needs a contact for the SEC:
``OLH_SEC_CONTACT="Name mail@example.com" uv run python domains/filings/tests/record.py sec_market.zip``."""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx

os.environ.update({f"OLH_{k}": "x" for k in ("POLARIS_ROOT_ID", "POLARIS_ROOT_SECRET", "S3_ROOT_USER")})
os.environ.update(OLH_S3_ROOT_PASSWORD="x" * 8, OLH_JWT_SECRET="x" * 48)

from openlakehouse.config import get_settings
from openlakehouse.pipelines.download import ask, client
from openlakehouse_filings import holders_source, insiders_source, offerings_source, source, trading, trading_source

SITE = "https://www.sec.gov"
# Berkshire Hathaway, Scion, Bridgewater, Pershing Square, Renaissance, the Swiss National Bank, Norges Bank and others.
MANAGERS = {
    int(c)
    for c in "1067983 1649339 1350694 1336528 1037389 1582202 1374170 1166559 1423053 1364742 102909 93751 1009207 "
    "1697748 1029160 1079114 1536411 1603466 1061768 1656456 937394 1283718".split()
}
TICKERS = set(
    "NVDA AAPL MSFT AMZN GOOGL META TSLA BRK.B JPM XOM KO AMD INTC F BAC PLTR T PFE WMT GME SPY QQQ IWM TLT GLD".split()
)
ROWS_EACH = 25
NOTICES_EACH = 400  # private offerings
# NVIDIA, Apple, Microsoft, Amazon, JPMorgan Chase, Exxon Mobil, Intel, Berkshire Hathaway, Occidental and Palantir.
ISSUERS = {int(c) for c in "1045810 320193 789019 1018724 19617 34088 50863 1067983 797468 1321655".split()}


def tsv(rows: list[dict[str, str | None]], columns: tuple[str, ...]) -> str:
    return "\n".join("\t".join(r) for r in [columns, *[[row[c.lower()] or "" for c in columns] for row in rows]]) + "\n"


def folder(tables: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in tables.items():
            z.writestr(name, text)
    return out.getvalue()


def offerings(http: httpx.Client, tmp: Path) -> dict[str, bytes]:
    """Of two quarters the notices of offerings that are in both, and others up to NOTICES_EACH."""
    read = {}
    for file in offerings_source.listed(http, SITE)[:2]:
        path = tmp / "file.zip"
        offerings_source.download(http, file, path)
        read[file.name] = {
            t: [r for part in offerings_source.read(path, t) for r in part.to_pylist()] for t in offerings_source.TABLES
        }
    both = set.intersection(*[{r["file_num"] for r in tables["FORMDSUBMISSION"]} for tables in read.values()])
    both = set(sorted(both)[: NOTICES_EACH // 4])
    parts = {}
    for name, tables in read.items():
        reports = sorted(
            tables["FORMDSUBMISSION"], key=lambda r: (r["file_num"] not in both, r["accessionnumber"][::-1])
        )
        kept = {r["accessionnumber"] for r in reports[:NOTICES_EACH]}
        parts[f"{name}_d.zip"] = folder(
            {
                f"{table}.tsv": tsv([r for r in rows if r["accessionnumber"] in kept], offerings_source.TABLES[table])
                for table, rows in tables.items()
            }
        )
    return parts


def main(target: str) -> None:
    http = client(headers=source.headers(get_settings().sec_contact))
    numbers: dict[str, str] = {}
    people: dict[str, int] = {}
    parts: dict[str, bytes] = {}
    wanted: set[str] = set()
    with tempfile.TemporaryDirectory() as tmp:
        for file in holders_source.listed(http, SITE)[:2]:
            path = Path(tmp) / "file.zip"
            holders_source.download(http, file, path)
            rows = [r for t in holders_source.read(path, "SUBMISSION", holders_source.REPORT) for r in t.to_pylist()]
            reports = {r["accession_number"]: r for r in rows if int(r["cik"]) in MANAGERS}
            covers = [
                r
                for t in holders_source.read(path, "COVERPAGE", holders_source.COVER)
                for r in t.to_pylist()
                if r["accession_number"] in reports
            ]
            held: dict[str, list[dict[str, str | None]]] = {}
            for t in holders_source.read(path, "INFOTABLE", holders_source.HOLDING):
                for r in t.to_pylist():
                    if r["accession_number"] in reports:
                        held.setdefault(r["accession_number"], []).append(r)
            kept = []
            for table in held.values():
                table.sort(key=lambda r: -float(r["value"] or 0))
                # The largest ones, and those of the newer file, so that purchases and sales are right.
                kept += [r for i, r in enumerate(table) if i < ROWS_EACH or r["cusip"] in wanted]
            if not wanted:
                wanted = {str(r["cusip"]) for r in kept}
            for r in kept:
                r["cusip"] = numbers.setdefault(str(r["cusip"]), f"T{len(numbers):08d}")
            parts[f"{file.name}_form13f.zip"] = folder(
                {
                    "SUBMISSION.tsv": tsv(list(reports.values()), holders_source.REPORT),
                    "COVERPAGE.tsv": tsv(covers, holders_source.COVER),
                    "INFOTABLE.tsv": tsv(kept, holders_source.HOLDING),
                }
            )
        for file in insiders_source.listed(http, SITE)[:2]:
            path = Path(tmp) / "file.zip"
            insiders_source.download(http, file, path)
            read = {
                table: [r for t in insiders_source.read(path, table) for r in t.to_pylist()]
                for table in insiders_source.TABLES
            }
            read["SUBMISSION"] = [r for r in read["SUBMISSION"] if int(r["issuercik"]) in ISSUERS]
            about = {r["accession_number"] for r in read["SUBMISSION"]}
            for r in read["REPORTINGOWNER"]:
                if r["accession_number"] in about:
                    n = people.setdefault(str(r["rptownercik"]), len(people) + 1)
                    r |= {"rptownercik": f"99{n:08d}", "rptownername": f"PERSON {n}"}
            parts[f"{file.name}_form345.zip"] = folder(
                {
                    f"{table}.tsv": tsv(
                        [r for r in rows if r["accession_number"] in about], insiders_source.TABLES[table]
                    )
                    for table, rows in read.items()
                }
            )
        for name, text in offerings(http, Path(tmp)).items():
            parts[name] = text
    quarter, missing = trading.current(), 0
    while sum(n.startswith("individual") for n in parts) < 2 and missing < 6:
        name = "individual_security_{}_q{}.zip".format(*quarter)
        r = ask(http, f"{SITE}/{trading_source.FOLDER}/{name}", "the SEC", expected=(200, 404), follow_redirects=True)
        if r.status_code == 200:
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                (inside,) = [n for n in z.namelist() if n.lower().endswith(".csv")]
                lines = z.read(inside).decode("utf-8-sig").splitlines()
            at = [c.lower() for c in next(csv.reader(lines[:1]))].index("ticker")
            rows = [x for x in lines[1:] if x.split(",")[at].strip('"') in TICKERS]
            parts[name] = folder({inside: "\n".join([lines[0], *rows]) + "\n"})
        else:
            missing += 1
        quarter = trading_source.before(quarter)
    body = ask(http, f"{SITE}/{trading_source.NAMES}", "the SEC", follow_redirects=True).json()
    letters = {t.replace(".", "") for t in TICKERS}
    at = body["fields"].index("ticker")
    body["data"] = [r for r in body["data"] if r[at].replace("-", "") in letters]
    parts["company_tickers_exchange.json"] = json.dumps(body).encode()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            print(name, len(data))
            z.writestr(name, data)


if __name__ == "__main__":
    main(sys.argv[1])
