"""Deterministic synthetic JSON API used only by the connector e2e tests (stdlib, no dependencies).

Serves the same 250 generated records through several pagination styles plus two small files:

  /v1/page/items?page=1&per_page=40     {"data": [...], "page": n, "total_pages": t}
  /v1/offset/items?offset=0&limit=40    {"items": [...], "total": 250}
  /v1/cursor/items?cursor=&limit=40     {"results": [...], "next_cursor": "c40" | null}
  /v1/link/items?page=1                 [...] with a `Link: <...>; rel="next"` header
  /v1/auth/items                        like /v1/page/items, requires `Authorization: Bearer olh-fixture-*`
  /noaa?stations=&startDate=&endDate=   real NOAA measurements, recorded in noaa_daily.csv (ADR-0115)
  /ecb/D.USD+JPY.EUR.SP00.A?startPeriod=&endPeriod=   real ECB rates, recorded in ecb_rates.csv (ADR-0116)
  /sec/api/xbrl/frames/us-gaap/Assets/USD/CY2025Q4I.json, /sec/submissions/CIK0000320193.json
                                        real figures of 13 companies, recorded in sec_filings.json (ADR-0117)
  /sec-site/files/..., /sec-site/data-research/...   what 22 large investors hold and how 25 US stocks and funds are
                                        traded, what insiders of 10 companies trade and 800 notices of
                                        private offerings, real rows in sec_market.zip (ADR-0154,
                                        ADR-0155, ADR-0195, ADR-0196)
  /cftc?$where=... between '' and ''     real positions in 4 futures markets, recorded in cftc_positions.csv (ADR-0120)
  /worldbank, /worldbank/CMO-Historical-Data-Monthly.xlsx
                                        real prices of 8 commodities, recorded in world_bank_prices.xlsx (ADR-0121)
  /wdi/country, /wdi/indicator/<code>   real figures of 12 countries since 2015, from the World Bank (ADR-0125)
  /treasury/<year>/all                  the US Treasury's own tables of daily rates, 2024 to 2026 (ADR-0123)
  /debt/v2/accounting/od/debt_to_penny?filter=record_date:gte:   what the US owes, 2024 to 2026 (ADR-0127)
  /debt/v1/accounting/mts/mts_table_9   the budget of the US government, July 2024 to November 2026 (ADR-0150)
  /debt/v1/accounting/dts/operating_cash_balance   its cash since October 2025 (ADR-0150)
  /debt/v1/accounting/dts/deposits_withdrawals_operating_cash   and what it moved on 324 days (ADR-0251)
  /treasurydirect/securities/auctioned   its auctions of the last 90 days (ADR-0147)
  /eurostat/prc_hicp_minr   monthly figures of European economies since 2023 (ADR-0132)
  /ember/release_generation_yearly_global.csv   electricity of 10 countries and groups, from Ember (ADR-0135)
  /bis/WS_CBPOL_csv_flat.zip   policy rates, consumer and house prices of 12 countries, from the BIS (ADR-0137)
  /bis/WS_XRU_csv_flat.zip, WS_EER_csv_flat.zip  exchange rates of all countries, from the BIS (ADR-0164)
  /bis/WS_TC_csv_flat.zip, WS_DSR_csv_flat.zip, WS_CREDIT_GAP_csv_flat.zip  debt by country, from the BIS (ADR-0168)
  /fdic/institutions, /fdic/financials, /fdic/failures   some 60 US banks since 2015, from the FDIC (ADR-0140)
  /fhfa/hpi_master.csv   house prices of some US states and cities, from the FHFA (ADR-0143)
  /tic/slt_table1.txt    who abroad holds American securities, from the US Treasury (ADR-0146)
  /ecb-yields/B.U2.EUR.4F.G_N_A.SV_C_YM.PY_10Y  the ECB's euro area yield curves, 2024 to 2026 (ADR-0126)
  /usda/psd_alldata_csv.zip             real balances of 5 farm goods in 8 countries, from the USDA (ADR-0122)
  /cfpb?date_received_min=&product=     complaints about US banks and lenders in 2024 and 2025, from the CFPB (ADR-0156)
  /ofr/v1/series/dataset?dataset=repo   hedge funds, repo and money market funds, from the US OFR (ADR-0158)
  /ofr/fsi.csv               stress in financial markets by day since 2000, from the US OFR (ADR-0259)
  /oecd/data/<table>/<key>   large economies and their forecasts, from the OECD (ADR-0159)
  /noaa/<file>, /usgs/query  storms in the USA and earthquakes, from NOAA and the USGS (ADR-0161)
  /bea/<table>.zip, /census/..., /fhfa-counties/...  US counties (BEA, Census Bureau, FHFA, ADR-0162)
  /owid/owid-co2-data.csv  emissions of countries, from Our World in Data (Global Carbon Budget, ADR-0163)
  /bts/<file>, /ourairports/airports.csv  flights of a week in September and October 2026, five airports (ADR-0171)
  /sba/<file>  small business loans of the US islands, Vermont and Delaware, edition of September 2026 (ADR-0172)
  /cms/<file>  spending of Medicare and Medicaid on drugs and care, editions of 2026 (ADR-0175)
  /fec/files/bulk-downloads/<file>  money in US election campaigns, 2022 to 2026 (ADR-0176)
  /nhtsa/<file>  deadly crashes in four small US states, and vehicle recalls (ADR-0181)
  /climdiv/, /climdiv/<file>  climate of 18 US counties and five states since 1895 (ADR-0207)
  /cbp/<folder>/, /cbp/<path>  businesses and jobs of all US counties, by industry for a few (ADR-0210)
  /irs-eo/eo1.csv ... eo4.csv  some of the nonprofits of the USA, without contact persons and streets (ADR-0212)
  /football/results.csv, goalscorers.csv, shootouts.csv  matches of 21 teams and all World Cups (ADR-0213)
  /ucdp/, /ucdp/ged/ged261-csv.zip, /ucdp/candidateged/*.csv  some conflict events, without headlines (ADR-0215)
  /unhcr/<list>/  refugees and asylum of sixteen origins in eleven years, as zip files (ADR-0217)
  /nadac/<path>  what some medicines cost US pharmacies in six years (ADR-0228)
  /acs/<path>  three editions of the American Community Survey for some areas (ADR-0232)
  /planet/<path>  temperatures, gases, sea ice and sea level of the planet (ADR-0238)
  /unpop/<file>   population of the world to 2100, a part of the UN's files (ADR-0240)
  /space/<path>   rocket launches and objects in orbit, a part of the catalogue GCAT (ADR-0241)
  /space/TAP/sync planets of 33 stars as the NASA Exoplanet Archive answers, whatever the question (ADR-0262)
  /dfa.zip        who owns the wealth of the USA, files of the Federal Reserve (ADR-0244)
  /borders.csv    who entered the USA at eleven land border crossings since 1996 (ADR-0247)
  /nhc/<path>     tracks of storms since 1975 from the National Hurricane Center (ADR-0248)
  /download-datasets, /fdc-datasets/<file>  670 foods of FoodData Central of the USDA (ADR-0250)
  /occupations/<path>, /dl_files/<path>  50 occupations of O*NET and of the Anthropic Economic Index (ADR-0253)
  /hmda/filers, /hmda/aggregations, /hmda/nationwide/aggregations   US mortgages of 2024 and 2025 in all states and
                                        of 12 lenders, from the service of the CFPB (ADR-0257)
  /bps/<folder>/, /bps/<path>  building permits of all US counties and states in four years (ADR-0211)
  /airdata/<file>  air quality in four small US states (ADR-0184)
  /irs-soi/<file>  moves and incomes in five US states, from tax returns (ADR-0186)
  /scorecard/<file>  colleges of five US states and what they teach (ADR-0187)
  /cdc/<path>  health of four US states and a few counties, causes of death and overdoses (ADR-0189)
  /federalregister/<path>  rules of two months and three years of presidential documents (ADR-0193)
  /flaws/<file>                         security flaws of the NVD, CISA, EPSS and CWE (ADR-0204)
  /epoch/<file>                         AI models, benchmarks, chips and data centers of Epoch AI (ADR-0194)
  POST /usaspending/search/...          contracts and grants of the US government, from USAspending.gov (ADR-0153)
  POST /hyperliquid                     coins, open interest, candles and funding, a few written by hand (ADR-0118)
  POST /numerai, /numerai-files/v6.0/   Numerai's API and files, a few rows written by hand (ADR-0119)
  /files/items.csv, /files/items.jsonl  the first 120 records as files
"""

from __future__ import annotations

import csv
import functools
import gzip
import hashlib
import io
import json
import re
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

N = 250
NOAA = Path(__file__).with_name("noaa_daily.csv")
ECB = Path(__file__).with_name("ecb_rates.csv")
SEC = Path(__file__).with_name("sec_filings.json")
SEC_SITE = Path(__file__).with_name("sec_market.zip")
CFTC = Path(__file__).with_name("cftc_positions.csv")
WORLD_BANK = Path(__file__).with_name("world_bank_prices.xlsx")
WDI = Path(__file__).with_name("world_bank_wdi.zip")
TREASURY = Path(__file__).with_name("treasury_rates.zip")
ECB_YIELDS = Path(__file__).with_name("ecb_yields.zip")
DEBT = Path(__file__).with_name("us_debt.zip")
EUROSTAT = Path(__file__).with_name("eurostat_europe.zip")
EMBER = Path(__file__).with_name("ember_electricity.zip")
BIS = Path(__file__).with_name("bis_statistics.zip")
FDIC = Path(__file__).with_name("fdic_banks.zip")
FHFA = Path(__file__).with_name("fhfa_house_prices.zip")
CONTRACTS = Path(__file__).with_name("us_contracts.zip")
GRANTS = Path(__file__).with_name("us_grants.zip")
CFPB = Path(__file__).with_name("cfpb_complaints.zip")
OFR = Path(__file__).with_name("ofr_funding.zip")
OECD = Path(__file__).with_name("oecd_economies.zip")
EMISSIONS = Path(__file__).with_name("emissions.zip")
COUNTIES = Path(__file__).with_name("us_counties.zip")
FLAWS = Path(__file__).with_name("vulnerabilities.zip")
AI_MODELS = Path(__file__).with_name("ai_models.zip")
REGULATIONS = Path(__file__).with_name("us_regulations.zip")
HEALTH = Path(__file__).with_name("us_health.zip")
COLLEGES = Path(__file__).with_name("us_colleges.zip")
MOVES = Path(__file__).with_name("us_moves.zip")
AIR = Path(__file__).with_name("us_air.zip")
CLIMATE = Path(__file__).with_name("us_climate.zip")
BUSINESSES = Path(__file__).with_name("us_businesses.zip")
NONPROFITS = Path(__file__).with_name("us_nonprofits.zip")
FOOTBALL = Path(__file__).with_name("football.zip")
CONFLICTS = Path(__file__).with_name("conflicts.zip")
REFUGEES = Path(__file__).with_name("refugees.zip")
MEDICINES = Path(__file__).with_name("us_medicines.zip")
HOUSEHOLDS = Path(__file__).with_name("us_households.zip")
PLANET = Path(__file__).with_name("planet.zip")
PEOPLE = Path(__file__).with_name("un_population.zip")
SPACE = Path(__file__).with_name("space.zip")
WEALTH = Path(__file__).with_name("wealth.zip")
BORDERS = Path(__file__).with_name("borders.zip")
HURRICANES = Path(__file__).with_name("hurricanes.zip")
FOODS = Path(__file__).with_name("foods.zip")
OCCUPATIONS = Path(__file__).with_name("occupations.zip")
MORTGAGES = Path(__file__).with_name("mortgages.zip")
PERMITS = Path(__file__).with_name("us_building_permits.zip")
ROADS = Path(__file__).with_name("us_roads.zip")
ELECTIONS = Path(__file__).with_name("us_elections.zip")
MEDICARE = Path(__file__).with_name("us_medicare.zip")
LOANS = Path(__file__).with_name("us_business_loans.zip")
FLIGHTS = Path(__file__).with_name("us_flights.zip")
HAZARDS = Path(__file__).with_name("noaa_usgs_hazards.zip")
TIC = Path(__file__).with_name("treasury_holdings.zip")
USDA = Path(__file__).with_name("usda_psd.zip")
NUMERAI = Path(__file__).with_name("numerai_example.json")
HYPERLIQUID = Path(__file__).with_name("hyperliquid_example.json")
CATEGORIES = ("alpha", "beta", "gamma", "delta")


def record(i: int) -> dict:
    return {
        "id": i,
        "name": f"item-{i:04d}",
        "category": CATEGORIES[i % len(CATEGORIES)],
        "price": round(1 + (i * 37 % 1000) / 10, 2),
        "in_stock": i % 3 != 0,
        "dims": {"w": i % 17, "h": i % 11},
        "tags": [f"t{i % 5}", f"t{i % 7}"],
        "updated_at": f"2024-{1 + i % 12:02d}-{1 + i % 28:02d}T00:00:00Z",
    }


RECORDS = [record(i) for i in range(1, N + 1)]


def fdic_answer(data: dict, q: dict[str, str]) -> dict:
    """Rows of one quarter, or all, or only the newest, a page at a time, as the FDIC answers."""
    rows = data["rows"]
    if quarter := re.search(r"REPDTE:(\d{8})", q.get("filters", "")):
        rows = [r for r in rows if r["REPDTE"] == quarter[1]]
    if q.get("sort_by") == "REPDTE":
        rows = sorted(rows, key=lambda r: r["REPDTE"], reverse=True)
    start, size = int(q.get("offset", 0)), int(q["limit"])
    meta = {"total": len(rows), "index": {"name": data["edition"]}}
    return {"meta": meta, "data": [{"data": r, "score": 0} for r in rows[start : start + size]]}


INBOX: dict[str, list] = {}


def folder(names: list[str]) -> tuple[int, bytes, str]:
    """A folder as the Census Bureau shows it."""
    row = '<tr><td><a href="{0}">{0}</a></td><td align="right">2025-06-26 08:00  </td><td>1M</td></tr>\n'
    page = "".join(row.format(n if "." in n else f"{n}/") for n in names)
    return (200, page.encode(), "text/html") if names else (404, b"", "text/plain")


def permits(path: str) -> tuple[int, bytes, str]:
    """A folder or a file of building permits of the Census Bureau."""
    with zipfile.ZipFile(PERMITS) as z:
        if path.endswith("/"):
            return folder(sorted(n[len(path) :] for n in z.namelist() if n.startswith(path)))
        return (200, z.read(path), "text/plain") if path in z.namelist() else (404, b"", "text/plain")


def site(archive: Path, path: str) -> tuple[int, bytes, str]:
    """A folder or a file of a source, from an archive with its folders."""
    with zipfile.ZipFile(archive) as z:
        if path.endswith("/") or not path:
            return folder(sorted({n[len(path) :].split("/")[0] for n in z.namelist() if n.startswith(path)}))
        return (200, z.read(path), "text/plain") if path in z.namelist() else (404, b"", "text/plain")


@functools.cache
def _mortgages() -> tuple[dict, dict]:
    """The recorded answers: numbers by question, and the lenders by year."""
    counts, lenders = {}, {}
    with zipfile.ZipFile(MORTGAGES) as z:
        for r in csv.DictReader(io.StringIO(z.read("counts.csv").decode())):
            row = {"count": int(r["loans"]), "sum": float(r["amount"]), "actions_taken": r["action"]}
            question = (r["year"], r["state"], r["lei"], r["split"])
            counts.setdefault(question, []).append({**row, r["split"]: r["part"]})
        for r in csv.DictReader(io.StringIO(z.read("lenders.csv").decode())):
            row = {"lei": r["lei"], "name": r["name"], "count": int(r["records"]), "period": int(r["year"])}
            lenders.setdefault(r["year"], []).append(row)
    return counts, lenders


def mortgages(path: str, q: dict[str, str]) -> tuple[int, dict]:
    counts, lenders = _mortgages()
    if q.get("years") not in lenders:
        return 400, {"errorType": "provide years", "message": "must provide years in the range of the data"}
    if path == "filers":
        return 200, {"institutions": lenders[q["years"]]}
    split = next(k for k in q if k not in ("years", "actions_taken", "states", "leis"))
    return 200, {"aggregations": counts.get((q["years"], q.get("states", ""), q.get("leis", ""), split), [])}


def businesses(path: str) -> tuple[int, bytes, str]:
    """A folder or a file of the Census Bureau. The texts lie in the fixture as they are, and go out as zips."""
    with zipfile.ZipFile(BUSINESSES) as z:
        if path.endswith("/"):
            inside = sorted({n[len(path) :].split("/")[0] for n in z.namelist() if n.startswith(path)})
            names = [n.replace(".txt", ".zip") if n.startswith("cbp") else n for n in inside]
            return folder(names)
        text = path.replace(".zip", ".txt")
        if text not in z.namelist():
            return 404, b"", "text/plain"
        if text == path:
            return 200, z.read(path), "text/plain"
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as out:
            out.writestr(text.rsplit("/", 1)[1], z.read(text))
        return 200, packed.getvalue(), "application/zip"


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, ctype: str = "application/json", headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, headers: dict | None = None) -> None:
        self._send(200, json.dumps(obj).encode(), headers=headers)

    def do_POST(self):  # noqa: N802
        if self.path.startswith("/inbox/"):  # what the platform tells people outside (ADR-0202)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            INBOX.setdefault(self.path, []).append(body)
            return self._json({})
        ask = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if urlparse(self.path).path == "/numerai":
            name = ask["variables"]["filename"]
            return self._json({"data": {"dataset": f"http://{self.headers['Host']}/numerai-files/{name}"}})
        if (path := urlparse(self.path).path).startswith("/usaspending/search/"):
            filters = ask["filters"]
            with zipfile.ZipFile(CONTRACTS if "A" in filters["award_type_codes"] else GRANTS) as z:
                answers = json.loads(z.read("answers.json"))
            year = filters["time_period"][0]["end_date"][:4]
            what = path.removeprefix("/usaspending/search/").strip("/")
            key = " ".join([what, year, str(ask.get("page", 1)), *filters.get("program_numbers", [])])
            return self._json(answers.get(key, {"page_metadata": {"hasNext": False}, "results": []}))
        if urlparse(self.path).path != "/hyperliquid":
            return self._send(404, b"not found", "text/plain")
        known, req = json.loads(HYPERLIQUID.read_text()), ask.get("req", ask)

        def of_coin(rows, name, time):
            return [r for r in rows if r[name] == req["coin"] and req["startTime"] <= r[time] <= req["endTime"]]

        if ask["type"] == "metaAndAssetCtxs":
            return self._json([{"universe": known["universe"]}, known["now"]])
        if ask["type"] == "predictedFundings":
            return self._json(known["venues"])
        if ask["type"] == "candleSnapshot":
            return self._json(of_coin(known["candles"], "s", "t"))
        if ask["type"] == "fundingHistory":
            return self._json(of_coin(known["funding"], "coin", "time"))
        return self._send(422, b"Failed to deserialize the JSON body into the target type", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        if self.path.startswith("/inbox/"):
            return self._json(INBOX.get(self.path, []))
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        num = lambda k, d: int(q.get(k, d))  # noqa: E731
        if u.path == "/health":
            return self._json({"ok": True})
        if u.path in ("/v1/page/items", "/v1/auth/items"):
            if u.path == "/v1/auth/items" and not self.headers.get("Authorization", "").startswith(
                "Bearer olh-fixture-"
            ):
                return self._send(401, b'{"error": "unauthorized"}')
            page, per = num("page", 1), num("per_page", 40)
            pages = -(-N // per)
            return self._json({"data": RECORDS[(page - 1) * per : page * per], "page": page, "total_pages": pages})
        if u.path == "/v1/offset/items":
            off, lim = num("offset", 0), num("limit", 40)
            return self._json({"items": RECORDS[off : off + lim], "total": N})
        if u.path == "/v1/cursor/items":
            start, lim = int(q.get("cursor", "c0")[1:] or 0), num("limit", 40)
            nxt = f"c{start + lim}" if start + lim < N else None
            return self._json({"results": RECORDS[start : start + lim], "next_cursor": nxt})
        if u.path == "/v1/link/items":
            page, per = num("page", 1), 40
            headers = {}
            if page * per < N:
                host = self.headers.get("Host", "synthetic-api:8000")
                headers["Link"] = f'<http://{host}/v1/link/items?page={page + 1}>; rel="next"'
            return self._json(RECORDS[(page - 1) * per : page * per], headers)
        if u.path == "/noaa":
            head, *rows = NOAA.read_text().splitlines(keepends=True)
            wanted = q["stations"].split(",")
            hit = [r for r in rows if r[1:12] in wanted and q["startDate"] <= next(csv.reader([r]))[5] <= q["endDate"]]
            return self._send(200, "".join([head, *hit]).encode(), "text/csv")
        if u.path.startswith("/ecb/D."):
            head, *rows = ECB.read_text().splitlines(keepends=True)
            wanted = u.path.split(".")[1].split("+")
            hit = [r for r in rows if r[:3] in wanted and q["startPeriod"] <= r[8:18] <= q["endPeriod"]]
            return self._send(200, "".join([head, *hit] if hit else []).encode(), "text/csv")
        if u.path == "/cftc":
            head, *rows = CFTC.read_text().splitlines(keepends=True)
            start, end = re.search(r"between '(.{10})' and '(.{10})'", q["$where"]).groups()
            first = num("$offset", 0)
            hit = [r for r in rows if start <= r.split('","')[1][:10] <= end][first : first + num("$limit", 1000)]
            return self._send(200, "".join([head, *hit]).encode(), "text/csv")
        if u.path == "/worldbank":
            return self._send(
                200, b'<a href="/worldbank/CMO-Historical-Data-Monthly.xlsx">Monthly prices</a>', "text/html"
            )
        if u.path == "/worldbank/CMO-Historical-Data-Monthly.xlsx":
            return self._send(200, WORLD_BANK.read_bytes(), "application/octet-stream")
        if u.path.startswith("/wdi/"):
            *_, kind, last = u.path.split("/")
            name = "country" if last == "country" else f"{'values' if '/all/' in u.path else kind}-{last}"
            with zipfile.ZipFile(WDI) as z:
                return self._send(200, z.read(f"{name}.json"), "application/json")
        if u.path.startswith("/treasury/"):
            name = f"{q.get('type')}-{u.path.split('/')[2]}.csv"
            with zipfile.ZipFile(TREASURY) as z:
                if name not in z.namelist():
                    return self._send(404, b'{"error": "no such year"}')
                return self._send(200, z.read(name), "text/csv")
        if u.path == "/treasurydirect/securities/auctioned":
            with zipfile.ZipFile(DEBT) as z:
                return self._send(200, z.read("auctioned.json"), "application/json")
        if u.path.startswith("/debt/"):
            with zipfile.ZipFile(DEBT) as z:
                rows = json.loads(z.read(f"{u.path.rsplit('/', 1)[1]}.json"))
            since, size, page = q["filter"].rsplit(":", 1)[1], num("page[size]", 100), num("page[number]", 1)
            hit = [r for r in rows if r["record_date"] >= since]
            return self._json(
                {"data": hit[(page - 1) * size : page * size], "meta": {"total-pages": -(-len(hit) // size)}}
            )
        if u.path.startswith("/eurostat/"):
            with zipfile.ZipFile(EUROSTAT) as z:
                return self._send(200, z.read(f"{u.path.rsplit('/', 1)[1]}.json"), "application/json")
        if u.path.startswith("/ember/"):
            with zipfile.ZipFile(EMBER) as z:
                return self._send(200, z.read(u.path.rsplit("/", 1)[1]), "text/csv")
        if u.path == "/fhfa/hpi_master.csv":
            with zipfile.ZipFile(FHFA) as z:
                return self._send(200, z.read("hpi_master.csv"), "text/csv")
        if u.path.startswith("/tic/"):
            with zipfile.ZipFile(TIC) as z:
                return self._send(200, z.read(u.path.removeprefix("/tic/")), "text/plain")
        if u.path.startswith("/bis/"):
            with zipfile.ZipFile(BIS) as z:
                return self._send(200, z.read(u.path.rsplit("/", 1)[1]), "application/zip")
        if u.path.startswith("/fdic/"):
            with zipfile.ZipFile(FDIC) as z:
                return self._json(fdic_answer(json.loads(z.read(f"{u.path.rsplit('/', 1)[1]}.json")), q))
        if u.path.startswith("/ecb-yields/"):
            *_, bonds, _, wanted = u.path.split(".")
            with zipfile.ZipFile(ECB_YIELDS) as z:
                head, *rows = z.read(f"{bonds}.csv").decode().splitlines(keepends=True)
            hit = [
                r
                for r, (kind, day, _) in zip(rows, csv.reader(rows), strict=True)
                if kind in wanted.split("+") and q["startPeriod"] <= day <= q["endPeriod"]
            ]
            return self._send(200, "".join([head, *hit] if hit else []).encode(), "text/csv")
        if u.path == "/usda/psd_alldata_csv.zip":
            return self._send(200, USDA.read_bytes(), "application/zip")
        if u.path.startswith("/numerai-files/v6.0/"):
            known, name = json.loads(NUMERAI.read_text()), u.path.rsplit("/", 1)[1]
            if name == "features.json":
                return self._json(known["features"])
            body = bytes.fromhex(known["files"][name.removesuffix(".parquet")])
            first, last = self.headers["Range"].removeprefix("bytes=").split("-")
            start = int(first) if first else max(0, len(body) - int(last))
            end = min(int(last) + 1, len(body)) if first and last else len(body)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(body)}")
            self.send_header("Content-Length", str(end - start))
            self.end_headers()
            self.wfile.write(body[start:end])
            return None
        if u.path == "/ofr/fsi.csv":
            return self._send(*site(OFR, "fsi.csv"))
        if u.path in ("/ofr/v1/series/dataset", "/ofr/hf/v1/series/dataset"):
            with zipfile.ZipFile(OFR) as z:
                return self._send(200, z.read(f"{q['dataset']}.json"), "application/json")
        if u.path.startswith("/flaws/"):
            wanted = u.path.removeprefix("/flaws/")
            with zipfile.ZipFile(FLAWS) as z:
                year = wanted.removeprefix("nvd/nvdcve-2.0-").split(".")[0]
                if wanted.startswith("nvd/") and f"nvd/{year}.json" not in z.namelist():
                    return self._send(404, b"not found", "text/plain")
                if wanted.endswith(".meta"):
                    checksum = hashlib.sha256(z.read(f"nvd/{year}.json")).hexdigest().upper()
                    return self._send(200, f"size:1\r\nsha256:{checksum}\r\n".encode(), "text/plain")
                if wanted.startswith("nvd/"):
                    return self._send(200, gzip.compress(z.read(f"nvd/{year}.json")), "application/gzip")
                if wanted == "epss.csv.gz":
                    return self._send(200, gzip.compress(z.read("epss.csv")), "application/gzip")
                if wanted == "kev.json":
                    return self._send(200, z.read("kev.json"), "application/json")
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w") as packed:
                    packed.writestr("cwec.xml", z.read("cwe.xml"))
            return self._send(200, out.getvalue(), "application/zip")
        if u.path.startswith("/epoch/"):
            wanted = u.path.removeprefix("/epoch/")
            with zipfile.ZipFile(AI_MODELS) as z:
                if wanted.endswith(".csv") and wanted in z.namelist():
                    return self._send(200, z.read(wanted), "text/csv")
                part = wanted.removesuffix(".zip").rsplit("/", 1)[-1] + "/"
                inside = [n for n in z.namelist() if n.startswith(part)]
                if not inside:
                    return self._send(404, b"not found", "text/plain")
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w") as packed:
                    for n in inside:
                        packed.writestr(n.removeprefix(part), z.read(n))
            return self._send(200, out.getvalue(), "application/zip")
        if u.path.startswith("/federalregister/"):
            first, kind = q.get("conditions[publication_date][gte]", ""), q.get("conditions[type][]", "")
            name = f"presidential {first[:4]}" if kind == "PRESDOCU" else f"rules {first[:7]}"
            if u.path.endswith("/agencies.json"):
                name = "agencies"
            elif u.path.endswith("/facets/monthly"):
                name = f"counts {kind}"
            with zipfile.ZipFile(REGULATIONS) as z:
                found = json.loads(z.read(f"{name}.json")) if f"{name}.json" in z.namelist() else []
            whole = not u.path.endswith("/documents.json")
            return self._json(found if whole else {"count": len(found), "results": found})
        if u.path.startswith("/cdc/"):
            name = "catalog.json" if u.path == "/cdc/api/catalog/v1" else u.path.rpartition("/")[2]
            with zipfile.ZipFile(HEALTH) as z:
                if name not in z.namelist():
                    return self._send(404, b"{}")
                return self._send(200, z.read(name), "application/json" if name.endswith("json") else "text/csv")
        if u.path == "/scorecard/":
            page = b'<a href="College_Scorecard_Raw_Data_11022026.zip">All data</a>'
            return self._send(200, page, "text/html")
        if u.path == "/scorecard/College_Scorecard_Raw_Data_11022026.zip":
            return self._send(200, COLLEGES.read_bytes(), "application/zip")
        if u.path.startswith("/irs-soi/"):
            with zipfile.ZipFile(MOVES) as z:
                if u.path[1:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[1:]), "text/csv")
        if u.path.startswith("/airdata/"):
            with zipfile.ZipFile(AIR) as z:
                if u.path[1:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[1:]), "application/zip")
        if u.path.startswith("/climdiv/"):
            with zipfile.ZipFile(CLIMATE) as z:
                if u.path == "/climdiv/":
                    page = "".join(f'<a href="{name}">{name}</a>\n' for name in z.namelist())
                    return self._send(200, page.encode(), "text/html")
                if u.path[9:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[9:]), "text/plain")
        if u.path.startswith("/cbp/"):
            return self._send(*businesses(u.path[5:]))
        if u.path.startswith("/ucdp/"):
            name = u.path[6:] or "index.html"
            with zipfile.ZipFile(CONFLICTS) as z:
                if name not in z.namelist():
                    return self._send(404, b"", "text/plain")
                written = {"Last-Modified": "Mon, 21 Dec 2026 09:00:00 GMT"}
                kind = "text/html" if name == "index.html" else "application/octet-stream"
                return self._send(200, z.read(name), kind, written)
        if u.path.startswith("/unhcr/"):
            with zipfile.ZipFile(REFUGEES) as z:
                if (name := u.path[7:].strip("/")) not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(name), "application/zip")
        if u.path.startswith("/acs/"):
            return self._send(*site(HOUSEHOLDS, u.path[5:]))
        if u.path.startswith("/planet/"):
            return self._send(*site(PLANET, u.path[8:]))
        if u.path.startswith("/space/"):
            return self._send(*site(SPACE, u.path[7:]))
        if u.path == "/dfa.zip":
            return self._send(200, WEALTH.read_bytes(), "application/zip")
        if u.path == "/download-datasets" or u.path.startswith("/fdc-datasets/"):
            return self._send(*site(FOODS, u.path[1:]))
        if u.path.startswith(("/occupations/", "/dl_files/")):  # the page links to the root of its site
            return self._send(*site(OCCUPATIONS, "occupations/" + u.path[1:].removeprefix("occupations/")))
        if u.path.startswith("/hmda/"):
            status, answer = mortgages(u.path.rsplit("/", 1)[1], q)
            return self._send(status, json.dumps(answer).encode())
        if u.path.startswith("/nhc/"):
            return self._send(*site(HURRICANES, u.path[5:]))
        if u.path == "/borders.csv":
            written = {"Last-Modified": "Mon, 23 Nov 2026 20:29:03 GMT"}
            return self._send(200, site(BORDERS, "crossings.csv")[1], "text/csv", written)
        if u.path.startswith("/unpop/"):  # the texts lie in the fixture as they are, and go out compressed
            status, body, kind = site(PEOPLE, u.path[7:].removesuffix(".gz"))
            return self._send(status, gzip.compress(body, mtime=0) if body else b"", kind)
        if u.path.startswith("/nadac/"):
            with zipfile.ZipFile(MEDICINES) as z:
                name = "items.json" if u.path.endswith("/items") else u.path.rsplit("/", 1)[-1]
                if name not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(name), "application/octet-stream")
        if u.path.startswith("/football/"):
            with zipfile.ZipFile(FOOTBALL) as z:
                if u.path[10:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[10:]), "text/csv")
        if u.path.startswith("/irs-eo/"):
            with zipfile.ZipFile(NONPROFITS) as z:
                if u.path[8:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                written = {"Last-Modified": "Mon, 07 Dec 2026 05:11:52 GMT"}
                return self._send(200, z.read(u.path[8:]), "text/csv", written)
        if u.path.startswith("/bps/"):
            return self._send(*permits(u.path[5:]))
        if u.path.startswith("/nhtsa/"):
            with zipfile.ZipFile(ROADS) as z:
                if u.path[7:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[7:]), "application/zip")
        if u.path.startswith("/fec/files/bulk-downloads/"):
            with zipfile.ZipFile(ELECTIONS) as z:
                if u.path[26:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[26:]), "application/octet-stream")
        if u.path.startswith("/cms/"):
            with zipfile.ZipFile(MEDICARE) as z:
                if u.path[5:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[5:]), "application/octet-stream")
        if u.path.startswith("/sba/"):
            with zipfile.ZipFile(LOANS) as z:
                if u.path[5:] not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(u.path[5:]), "application/octet-stream")
        if u.path.startswith(("/bts/", "/ourairports/")):
            file = u.path.split("/", 2)[2].replace("Download_Lookup.asp", "airlines.csv")
            with zipfile.ZipFile(FLIGHTS) as z:
                if file not in z.namelist():
                    return self._send(404, b"", "text/plain")
                return self._send(200, z.read(file), "application/octet-stream")
        if u.path == "/owid/owid-co2-data.csv":
            with zipfile.ZipFile(EMISSIONS) as z:
                return self._send(200, z.read("owid-co2-data.csv"), "text/csv")
        if u.path.startswith(("/bea/", "/census/", "/fhfa-counties/")):
            with zipfile.ZipFile(COUNTIES) as z:
                if u.path.startswith("/fhfa-counties/"):
                    return self._send(200, z.read("hpi_at_county.xlsx"), "application/octet-stream")
                if u.path.startswith("/census/"):
                    known = u.path.endswith("co-est2025-alldata.csv")
                    return (
                        self._send(200, z.read("people.csv"), "text/csv")
                        if known
                        else self._send(404, b"", "text/html")
                    )
                table, body = u.path[5:].removesuffix(".zip"), io.BytesIO()
                with zipfile.ZipFile(body, "w", zipfile.ZIP_DEFLATED) as out:
                    out.writestr(f"{table}__ALL_AREAS_1969_2025.csv", z.read(f"{table}.csv"))
                return self._send(200, body.getvalue(), "application/zip")
        if u.path.startswith("/noaa/"):
            name = u.path.removeprefix("/noaa/")
            with zipfile.ZipFile(HAZARDS) as z:
                if not name:
                    return self._send(200, z.read("index.html"), "text/html")
                return self._send(200, gzip.compress(z.read(name.removesuffix(".gz"))), "application/octet-stream")
        if u.path == "/usgs/query":
            with zipfile.ZipFile(HAZARDS) as z:
                name = f"{q['starttime'][:4]}.csv"
                known = name in z.namelist()
                text = z.read(name if known else "2025.csv").decode()
            return self._send(200, (text if known else text.split("\n")[0]).encode(), "text/csv")
        if u.path.startswith("/oecd/data/"):
            name = next(
                n
                for part, n in (
                    ("C2018", "prices"),
                    ("DF_PRICES_ALL", "prices_before"),
                    ("DF_EO", "outlook"),
                    ("/.M.", "month"),
                    ("/.Q.", "quarter"),
                )
                if part in u.path
            )
            with zipfile.ZipFile(OECD) as z:
                return self._send(200, z.read(f"{name}.csv"), "text/csv")
        if u.path == "/cfpb":
            with zipfile.ZipFile(CFPB) as z:
                answers = json.loads(z.read("answers.json"))
            key = f"{q['date_received_min']} {q['date_received_max']} {q.get('product', '')}".strip()
            if key not in answers:
                return self._send(404, b"not recorded", "text/plain")
            return self._json(answers[key])
        if u.path.startswith("/sec-site/"):
            with zipfile.ZipFile(SEC_SITE) as z:
                there, name = z.namelist(), u.path.rsplit("/", 1)[1]
                kind = {
                    "form-13f-data-sets": "form13f",
                    "insider-transactions-data-sets": "form345",
                    "form-d-data-sets": "_d.zip",
                }.get(name)
                if kind:
                    page = "".join(f'<a href="/sec-site/files/{n}">{n}</a>' for n in there if kind in n)
                    return self._send(200, page.encode(), "text/html")
                if name not in there:
                    return self._send(404, b"not published", "text/plain")
                return self._send(200, z.read(name), "application/octet-stream")
        if u.path.startswith("/sec/"):
            known = json.loads(SEC.read_text())
            name = u.path.removesuffix(".json")
            if name.startswith("/sec/submissions/CIK"):
                found = known["companies"].get(name.removeprefix("/sec/submissions/CIK"))
            else:
                rows = known["frames"].get(name.removeprefix("/sec/api/xbrl/frames/us-gaap/"))
                found = {"data": rows} if rows else None
            # The SEC refuses programs that do not say who runs them.
            if "@" not in self.headers.get("User-Agent", ""):
                return self._send(403, b"Undeclared Automated Tool", "text/html")
            return self._json(found) if found else self._send(404, b"<Error><Code>NoSuchKey</Code></Error>", "text/xml")
        if u.path == "/files/items.csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["id", "name", "category", "price", "in_stock"])
            for r in RECORDS[:120]:
                w.writerow([r["id"], r["name"], r["category"], r["price"], str(r["in_stock"]).lower()])
            return self._send(200, buf.getvalue().encode(), "text/csv")
        if u.path == "/files/items.jsonl":
            body = "\n".join(json.dumps(r) for r in RECORDS[:120]).encode()
            return self._send(200, body, "application/x-ndjson")
        return self._send(404, b'{"error": "not found"}')

    def log_message(self, fmt: str, *args) -> None:  # keep the fixture quiet
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()  # noqa: S104 — container-internal fixture
