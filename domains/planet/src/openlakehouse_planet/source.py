"""Download the monthly series about the whole planet, without a key: temperatures from the National Centers for
Environmental Information, gases from the Global Monitoring Laboratory and sea level from the Laboratory for Satellite
Altimetry (all NOAA, works of the US government), and sea ice from the National Snow and Ice Data Center.

Each line of a file with figures is kept as it is delivered."""

from __future__ import annotations

import re
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client, listing

_VERSION = re.compile(r"^v(\d+)(?:\.(\d+))?$")
_FILE = re.compile(r"^aravg\.mon\.(land_ocean|land|ocean)\.(\w+)\.(\w+)\.v[\d.]+\.(\d{6})\.asc$")
# Latitudes in the names of the files, and what the zone is called here
ZONES = {
    ("90S", "90N"): "globe",
    ("00N", "90N"): "northern_half",
    ("90S", "00N"): "southern_half",
    ("60N", "90N"): "60N_90N",
    ("30N", "60N"): "30N_60N",
    ("00N", "30N"): "00N_30N",
    ("30S", "00N"): "30S_00N",
    ("60S", "30S"): "60S_30S",
    ("90S", "60S"): "90S_60S",
}
# File at the laboratory: gas, zone
GASES = {
    "co2/co2_mm_mlo.csv": ("CO2", "mauna_loa"),
    "co2/co2_mm_gl.csv": ("CO2", "globe"),
    "ch4/ch4_mm_gl.csv": ("CH4", "globe"),
    "n2o/n2o_mm_gl.csv": ("N2O", "globe"),
}
SEAS = {"north": ("N", "northern_half"), "south": ("S", "southern_half")}
SEA_LEVEL = "slr_sla_gbl_free_ref_90.csv"  # without the seasons, from the satellites on the same track


class Urls(NamedTuple):
    temperatures: str
    gases: str
    ice: str
    sea_level: str


class File(NamedTuple):
    series: str  # temperature, gas, ice or sea_level
    part: str  # land_ocean, land or ocean, the gas, or the sea
    zone: str
    url: str


def _temperature_files(http: httpx.Client, base: str, wait_s: float) -> list[File]:
    whose = "the National Centers for Environmental Information"
    versions = [v for v in listing(http, base, whose, wait_s) if _VERSION.match(v)]
    if not versions:
        raise SourceError(f"The list of files of {whose} has no version of the global temperatures")
    newest = max(versions, key=lambda v: tuple(int(n or 0) for n in _VERSION.match(v).groups()))  # type: ignore[union-attr]
    folder = f"{base}/{newest}/access/timeseries"
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for name in listing(http, folder, whose, wait_s):
        m = _FILE.match(name)
        zone = ZONES.get((m[2], m[3])) if m else None
        if m and zone and (zone == "globe" or m[1] == "land_ocean"):
            found[(m[1], zone)] = max(found.get((m[1], zone), ("", "")), (m[4], name))
    missing = {("land", "globe"), ("ocean", "globe"), *(("land_ocean", z) for z in ZONES.values())} - set(found)
    if missing:
        raise SourceError(f"The list of files of {whose} lacks {sorted(missing)}")
    return [
        File("temperature", surface, zone, f"{folder}/{name}") for (surface, zone), (_, name) in sorted(found.items())
    ]


def files(http: httpx.Client, urls: Urls, wait_s: float = 1.0) -> list[File]:
    return [
        *_temperature_files(http, urls.temperatures, wait_s),
        *(File("gas", gas, zone, f"{urls.gases}/{path}") for path, (gas, zone) in GASES.items()),
        *_ice_files(http, urls.ice, wait_s),
        File("sea_level", "sea_level", "globe", f"{urls.sea_level}/{SEA_LEVEL}"),
    ]


_ICE = re.compile(r'href="([NS])_(\d\d)_extent_v(\d+)\.(\d+)\.csv"')


def _ice_files(http: httpx.Client, base: str, wait_s: float) -> list[File]:
    """One file for each month of the year, of the newest version. The version is in the name."""
    out = []
    for sea, (letter, zone) in SEAS.items():
        folder = f"{base}/{sea}/monthly/data"
        what = "the list of files of the National Snow and Ice Data Center"
        text = ask(http, f"{folder}/", what, wait_s, follow_redirects=True).text
        found = [(int(a), int(b), m) for which, m, a, b in _ICE.findall(text) if which == letter]
        months = {m: max((a, b) for a, b, other in found if other == m) for _, _, m in found}
        if len(months) != 12:
            raise SourceError(f"T{what[1:]} has {len(months)} of 12 months for the {sea}")
        for month, (a, b) in sorted(months.items()):
            out.append(File("ice", sea, zone, f"{folder}/{letter}_{month}_extent_v{a}.{b}.csv"))
    return out


def lines(http: httpx.Client, found: list[File], wait_s: float = 1.0) -> pa.Table:
    """Every line with figures of the files: those that begin with a number."""
    out: dict[str, list[str | int]] = {k: [] for k in ("series", "part", "zone", "file", "line", "text")}
    for f in found:
        name = f.url.rsplit("/", 1)[-1]
        text = ask(http, f.url, f"the file {name}", wait_s, follow_redirects=True).text
        rows = [(i, x.strip()) for i, x in enumerate(text.splitlines(), 1) if re.match(r"\s*\d", x)]
        if not rows:
            raise SourceError(f"The file {name} at {httpx.URL(f.url).host} has no figures")
        for i, row in rows:
            for k, v in zip(out, (f.series, f.part, f.zone, name, i, row), strict=True):
                out[k].append(v)
    return pa.table(out).cast(pa.schema([(k, pa.int32() if k == "line" else pa.string()) for k in out]))


__all__ = ["File", "SourceError", "Urls", "client", "files", "lines"]
