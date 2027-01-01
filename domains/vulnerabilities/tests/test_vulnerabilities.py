"""The security flaws pipeline on real records of the NVD, CISA, EPSS and CWE. ``live.py`` asks the sources."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_vulnerabilities import makers, source
from openlakehouse_vulnerabilities import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/vulnerabilities.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_vulnerabilities", dt.date(2026, 12, 27)


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id, self.checks = catalog, params, f"r{id(self)}", {}

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


class Site:
    """The four sources with the recorded files."""

    def __init__(self):
        self.files, self.asked, self.wrong_checksum = dict(FILES), [], False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        self.asked.append(name)
        if found := re.fullmatch(r"nvdcve-2\.0-(\d{4})\.(meta|json\.gz)", name):
            if f"nvd/{found[1]}.json" not in self.files:
                return httpx.Response(404)
            body = self.files[f"nvd/{found[1]}.json"]
            if found[2] == "meta":
                checksum = "0" * 64 if self.wrong_checksum else hashlib.sha256(body).hexdigest().upper()
                return httpx.Response(200, text=f"size:{len(body)}\r\nsha256:{checksum}\r\n")
            return httpx.Response(200, content=gzip.compress(body))
        if name.startswith("known"):
            return httpx.Response(200, content=self.files["kev.json"])
        if name == "epss_scores-current.csv.gz":
            return httpx.Response(302, headers={"location": "https://epss.empiricalsecurity.com/epss_2026.csv.gz"})
        if name.startswith("epss"):
            return httpx.Response(200, content=gzip.compress(self.files["epss.csv"]))
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as packed:
            packed.writestr("cwec.xml", self.files["cwe.xml"])
        return httpx.Response(200, content=out.getvalue())

    def flaws(self, year: int) -> list[dict]:
        return [r["cve"] for r in json.loads(self.files[f"nvd/{year}.json"])["vulnerabilities"]]

    def write(self, year: int, flaws: list[dict]) -> None:
        head = {"format": "NVD_CVE", "version": "2.0"}
        self.files[f"nvd/{year}.json"] = json.dumps({**head, "vulnerabilities": [{"cve": f} for f in flaws]}).encode()


def catalog(path) -> SqlCatalog:
    return SqlCatalog("t", uri=f"sqlite:///{path}/c.db", warehouse=f"file://{path}/wh")


def run(where, site: Site | None = None, **params) -> Ctx:
    ctx = Ctx(where, **params)
    ctx.loaded = mod.ingest(ctx, httpx.MockTransport(site or Site()), 0, TODAY)
    mod.refine(ctx)
    ctx.outcome = mod.build_gold(ctx, TODAY)
    return ctx


@pytest.fixture(scope="module")
def gold(tmp_path_factory) -> Ctx:
    return run(catalog(tmp_path_factory.mktemp("flaws")))


def test_every_check_passes_and_every_table_has_rows(gold):
    assert gold.checks and all(gold.checks.values()), gold.checks
    for ident in mod.GOLD.values():
        assert gold.rows(f"SELECT count(*) > 0 FROM lakehouse.{ident}") == [(True,)], ident


def test_well_known_flaws_have_their_maker_score_and_attacks(gold):
    found = {
        r[0]: r[1:]
        for r in gold.rows(
            f"SELECT cve_id, maker_name, severity, score, is_exploited, is_ransomware FROM {GOLD}.dim_flaw "
            "WHERE cve_id IN ('CVE-2021-44228', 'CVE-2017-0144', 'CVE-2014-0160', 'CVE-2024-3094')"
        )
    }
    assert found["CVE-2021-44228"] == ("Apache", "CRITICAL", 10.0, True, True)
    assert found["CVE-2017-0144"] == ("Microsoft", "HIGH", 8.8, True, True)
    assert found["CVE-2014-0160"] == ("OpenSSL", "HIGH", 7.5, True, False)
    assert found["CVE-2024-3094"][1:4] == ("CRITICAL", 10.0, False)


def test_withdrawn_flaws_are_kept_in_silver_only(gold):
    withdrawn = {f["id"] for y in range(2002, 2027) for f in Site().flaws(y) if f["vulnStatus"] == "Rejected"}
    assert withdrawn
    assert withdrawn == {
        c for (c,) in gold.rows("SELECT cve_id FROM lakehouse.slv_vulnerabilities.flaws WHERE status = 'Rejected'")
    }
    assert not withdrawn & {c for (c,) in gold.rows(f"SELECT cve_id FROM {GOLD}.dim_flaw")}


def test_attacks_are_those_of_cisa_with_the_days_until_they_were_known(gold):
    kev = json.loads(FILES["kev.json"])["vulnerabilities"]
    rows = gold.rows(
        f"SELECT cve_id, added_on, is_ransomware, days_until_known, published_on FROM {GOLD}.fct_exploited"
    )
    assert {(r[0], str(r[1]), r[2]) for r in rows} == {
        (k["cveID"], k["dateAdded"], k["knownRansomwareCampaignUse"] == "Known") for k in kev
    }
    assert all(r[3] == (r[1] - r[4]).days for r in rows)
    ((month,),) = gold.rows(f"SELECT sum(exploited)::INTEGER FROM {GOLD}.fct_month")
    assert month == len(kev)


def test_a_month_adds_up_and_the_last_one_is_not_complete(gold):
    assert gold.rows(
        f"SELECT count(*) FROM {GOLD}.fct_month WHERE flaws <> critical + high + medium + low + not_scored"
    ) == [(0,)]
    assert gold.rows(f"SELECT max(month) FILTER (is_complete), max(month) FROM {GOLD}.fct_month") == [
        (dt.date(2026, 11, 1), dt.date(2026, 12, 1))
    ]


def test_every_join_finds_its_row_and_every_column_is_explained(gold):
    for j in mod.pipeline.joins:
        on = f"f.{j.column} = d.{j.to_column}"
        missing = f"SELECT count(*) FROM lakehouse.{j.table} f ANTI JOIN lakehouse.{j.to} d ON {on} "
        assert gold.rows(f"{missing} WHERE f.{j.column} IS NOT NULL") == [(0,)], j
    for ident in mod.GOLD.values():
        table = gold.catalog.load_table(ident)
        assert not {f.name for f in table.schema().fields} - set(mod.DOCS), ident
        assert "MITRE" in table.properties["comment"]


def test_only_files_that_changed_are_loaded_again(tmp_path):
    where, site = catalog(tmp_path), Site()
    run(where, site, first_file=2025)
    site.asked.clear()
    changed = site.flaws(2026)
    gone = next(f for f in changed if f["vulnStatus"] != "Rejected" and "cisaExploitAdd" not in f)
    gone["vulnStatus"] = "Rejected"
    site.write(2026, changed)
    again = run(where, site, first_file=2025)
    assert [n for n in site.asked if n.endswith(".json.gz")] == ["nvdcve-2.0-2026.json.gz"]
    assert again.loaded.message.startswith(f"{len(changed)} flaws from 1 files")
    assert again.rows(f"SELECT count(*) FROM {GOLD}.dim_flaw WHERE cve_id = '{gone['id']}'") == [(0,)]


def test_a_year_that_is_late_warns_and_a_hole_stops_the_run(tmp_path):  # ADR-0260
    where, site = catalog(tmp_path), Site()
    ctx = Ctx(where, first_file=2025)
    mod.ingest(ctx, httpx.MockTransport(site), 0, dt.date(2027, 1, 1))
    late = next(k for k in ctx.checks if "the file of 2027 is there" in k)
    assert ctx.checks[late] is False and ctx.rows(f"SELECT max(file) FROM lakehouse.{mod.RAW}") == [(2026,)]
    ctx = Ctx(where, first_file=2025)
    mod.ingest(ctx, httpx.MockTransport(site), 0, TODAY)
    assert all(ctx.checks.values()), ctx.checks
    del site.files["nvd/2025.json"]
    with pytest.raises(source.SourceError, match="no file for 2025, but the one for 2026 is there"):
        mod.ingest(Ctx(where, first_file=2025), httpx.MockTransport(site), 0, TODAY)
    del site.files["nvd/2026.json"]
    with pytest.raises(source.SourceError, match="no file for 2025"):
        mod.ingest(Ctx(where, first_file=2025), httpx.MockTransport(site), 0, TODAY)


def test_a_system_that_only_ships_a_product_does_not_count_as_its_maker(tmp_path):
    where, site = catalog(tmp_path), Site()
    flaw = next(f for f in site.flaws(2026) if f.get("configurations"))

    def group(name):
        return {"nodes": [{"cpeMatch": [{"vulnerable": True, "criteria": f"cpe:2.3:a:{name}:1:*"}]}]}

    flaw |= {"affected": [], "configurations": [group("openssl:openssl"), group("debian:debian_linux")]}
    site.write(2026, [flaw])
    kev = json.loads(site.files["kev.json"])
    site.files["kev.json"] = json.dumps({**kev, "count": 1, "vulnerabilities": kev["vulnerabilities"][:1]}).encode()
    ctx = run(where, site, first_file=2026)
    assert ctx.rows(f"SELECT maker_name, product, is_main FROM {GOLD}.fct_flaw_product ORDER BY 1") == [
        ("Debian", "debian linux", False),
        ("Openssl", "openssl", True),
    ]
    assert ctx.rows(f"SELECT maker, flaws FROM {GOLD}.dim_maker ORDER BY 1") == [("debian", 0), ("openssl", 1)]
    assert ctx.rows(f"SELECT maker FROM {GOLD}.fct_maker_year") == [("openssl",)]


def test_one_maker_has_one_name():
    assert {makers.key(n) for n in ("Google", "Google Inc.", "Google LLC", "google")} == {"google"}
    assert makers.key("Apache Software Foundation") == "apache" and makers.key("hewlett_packard") == "hewlettpackard"
    assert [makers.key(n) for n in ("n/a", "Unknown", "unspecified", "", None)] == [None] * 5
    assert makers.key("Project") == "project"  # nothing would be left
    pairs = [("spring", "vmware")] * 5 + [("odd", "x"), ("odd", "y"), ("odd", "z")]
    assert makers.same(pairs) == {"spring": "vmware"}
    assert makers.label("vmware", Counter({"Spring": 90, "VMware": 20, "vmware": 40}), "vmware") == "VMware"
    assert makers.label("intel", Counter({"intel": 90, "Intel Corporation": 2}), "intel") == "Intel"
    assert makers.label("qualcomm", Counter({"Qualcomm, Inc.": 5}), "qualcomm") == "Qualcomm"
    assert makers.label("foo", Counter(), "foo_bar") == "Foo Bar"


def test_a_record_that_lies_over_two_parts_of_the_file_is_read_whole(monkeypatch):
    whole = list(source.records(io.BytesIO(gzip.compress(FILES["nvd/2021.json"])), 2021))
    monkeypatch.setattr(source, "CHUNK", 997)
    assert list(source.records(io.BytesIO(gzip.compress(FILES["nvd/2021.json"])), 2021)) == whole
    with pytest.raises(source.SourceError, match="cut off"):
        list(source.records(io.BytesIO(gzip.compress(FILES["nvd/2021.json"][:-500])), 2021))


def test_a_file_that_is_not_whole_or_has_another_format_stops_the_run(tmp_path):
    site = Site()
    site.wrong_checksum = True
    with pytest.raises(source.SourceError, match="not the one of its checksum"):
        run(catalog(tmp_path), site, first_file=2026)
    site = Site()
    site.files["nvd/2026.json"] = b'{"format": "OTHER", "vulnerabilities": []}'
    with pytest.raises(source.SourceError, match="another format"):
        run(catalog(tmp_path), site, first_file=2026)
    for name, body, message in (
        ("kev.json", b'{"count": 5, "vulnerabilities": [{}]}', "says 5"),
        ("epss.csv", b"cve,epss\n", "another format"),
        ("cwe.xml", b"<html/>", "no kinds"),
    ):
        site = Site()
        site.files[name] = body
        with pytest.raises(source.SourceError, match=message):
            run(catalog(tmp_path), site, first_file=2026)


def test_attacks_on_flaws_that_nobody_knows_stop_the_run(tmp_path):
    site = Site()
    kev = json.loads(site.files["kev.json"])
    for i, k in enumerate(kev["vulnerabilities"][:20]):
        k["cveID"] = f"CVE-2026-9{i:06}"
    site.files["kev.json"] = json.dumps(kev).encode()
    with pytest.raises(DataQualityError, match="20 of"):
        run(catalog(tmp_path), site)


def test_the_first_file_must_be_there():
    with pytest.raises(ValueError, match="from 2002 to"):
        mod.pipeline.validate({"first_file": 1999})
