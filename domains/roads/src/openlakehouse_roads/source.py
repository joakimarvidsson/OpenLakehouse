"""Download every deadly crash on the roads of the USA since 1975 and every vehicle recall since 1966, from the files of
the National Highway Traffic Safety Administration (NHTSA): works of the US government, without a key.

The crashes are the Fatality Analysis Reporting System (FARS), one ZIP file of 5 to 35 MB for each year. Only the
columns that this pipeline uses are kept: not the number of the vehicle, the zip code of the driver, their convictions,
the race of a person or the road and place in words. People who lived are not kept at all. The recalls are two files,
the newer one changes every day."""

from __future__ import annotations

import datetime as dt
import io
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

FIRST_YEAR = 1975
FIRST_ALCOHOL_YEAR = 1982
WHO = "the National Highway Traffic Safety Administration"
CRASH_FILE = "nhtsa/downloads/FARS/{year}/National/FARS{year}NationalCSV.zip"
RECALL_FILES = {"until 2009": "odi/ffdd/rcl/FLAT_RCL_PRE_2010.zip", "since 2010": "odi/ffdd/rcl/FLAT_RCL_POST_2010.zip"}


class Kind(NamedTuple):
    file: str  # in the ZIP file of a year, in small letters
    kept: str  # columns, empty in the years that do not have them
    rows: str = "true"


CRASH_KINDS: dict[str, Kind] = {
    "crashes": Kind(
        "accident.csv",
        "state st_case county year month day hour minute lgt_cond weather fatals persons ve_forms land_use road_fnc "
        "rur_urb latitude longitud",
    ),
    "vehicles": Kind("vehicle.csv", "st_case veh_no hit_run speedrel"),
    "deaths": Kind("person.csv", "st_case veh_no per_no age sex per_typ inj_sev body_typ", "trim(inj_sev) = '4'"),
    "alcohol": Kind("midrvacc.csv", "st_case a1 a2 a3 a4 a5 a6 a7 a8 a9 a10"),
}
NEEDED = {"st_case", "fatals", "state", "inj_sev", "per_typ", "body_typ", "hit_run", "a1", "a10"}

# The file of the recalls has no header. These are its columns in their order, those with a dash are not kept.
RECALL_COLUMNS = (
    "record_id campaign make model model_year -maker_campaign component filed_by -built_from -built_until kind units "
    "owners_told_on started_by manufacturer reported_on -created_on -rule_part standard defect consequence remedy "
    "-notes component_id -part_name -part_description -part_number do_not_drive park_outside"
).split()
RECALL_KEPT = [c for c in RECALL_COLUMNS if not c.startswith("-")]


class Loaded(NamedTuple):
    version: str  # when the file was changed
    tables: dict[str, pa.Table]


def crashes(
    http: httpx.Client, url: str, year: int, known: str | None = None, may_lack: bool = False, wait_s: float = 1.0
) -> Loaded | None:
    """The crashes of a year as text, or nothing: when the file is still the version ``known``, or not there yet and
    ``may_lack``."""
    path = CRASH_FILE.format(year=year)
    if (found := _download(http, url, path, known, may_lack, wait_s)) is None:
        return None
    version, body = found
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            inside = {name.lower().rsplit("/", 1)[-1]: name for name in z.namelist()}
            return Loaded(
                version,
                {
                    kind: _table(z, inside[details.file], details)
                    for kind, details in CRASH_KINDS.items()
                    if kind != "alcohol" or year >= FIRST_ALCOHOL_YEAR
                },
            )
    except (zipfile.BadZipFile, duckdb.Error, KeyError, ValueError) as e:
        raise SourceError(f"The file {path} of {WHO} has another format: {type(e).__name__} {str(e)[:300]}") from e


def recalls(http: httpx.Client, url: str, part: str, known: str | None = None, wait_s: float = 1.0) -> Loaded | None:
    """The recalls of one of the two files as text, or nothing when it is still the version ``known``."""
    path = RECALL_FILES[part]
    if (found := _download(http, url, path, known, False, wait_s)) is None:
        return None
    version, body = found
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            (name,) = z.namelist()
            lines = z.read(name).decode("cp1252", "replace").split("\n")
    except (zipfile.BadZipFile, ValueError) as e:
        raise SourceError(f"The file {path} of {WHO} has another format: {str(e)[:300]}") from e
    # A few lines have a control character and nothing else.
    rows = [row for line in lines if len(row := line.rstrip("\r").split("\t")) > 1]
    if not rows or any(len(row) != len(RECALL_COLUMNS) for row in rows):
        raise SourceError(f"The file {path} of {WHO} has another number of columns")
    data = {c: [row[i].strip() or None for row in rows] for i, c in enumerate(RECALL_COLUMNS) if c in RECALL_KEPT}
    return Loaded(version, {"recalls": pa.table(data, schema=pa.schema([(c, pa.string()) for c in RECALL_KEPT]))})


def _download(
    http: httpx.Client, url: str, path: str, known: str | None, may_lack: bool, wait_s: float
) -> tuple[str, bytes] | None:
    r = ask(
        http,
        f"{url}/{path}",
        f"the file {path} of {WHO}",
        wait_s,
        (200, 304, 404) if may_lack else (200, 304),
        follow_redirects=True,
        headers={"If-Modified-Since": known} if known else None,
    )
    if r.status_code != 200:
        return None
    version = r.headers.get("last-modified") or dt.datetime.now(dt.UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    return None if version == known else (version, r.content)


def _table(z: zipfile.ZipFile, name: str, kind: Kind) -> pa.Table:
    """The kept columns of a file as text. Names and order of the columns differ from year to year."""
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "file.csv"
        with z.open(name) as packed:
            head = packed.readline().decode("utf-8-sig").strip().lower().replace('"', "").split(",")
            with saved.open("w", encoding="utf-8", newline="") as out:
                shutil.copyfileobj(io.TextIOWrapper(packed, "latin-1", newline=""), out, 1 << 20)
        wanted = kind.kept.split()
        if lacking := [c for c in wanted if c in NEEDED and c not in head]:
            raise ValueError(f"{name} has no column {', '.join(lacking)}")
        columns = ", ".join(f"trim({c}) AS {c}" if c in head else f"NULL::VARCHAR AS {c}" for c in wanted)
        return (
            duckdb.connect()
            .sql(
                f"SELECT {columns} FROM read_csv(?, auto_detect = false, header = false, delim = ',', quote = '\"', "  # noqa: S608
                f"escape = '\"', columns = {dict.fromkeys(head, 'VARCHAR')}) WHERE {kind.rows}",
                params=[str(saved)],
            )
            .to_arrow_table()
        )


__all__ = [
    "CRASH_KINDS",
    "FIRST_ALCOHOL_YEAR",
    "FIRST_YEAR",
    "RECALL_FILES",
    "RECALL_KEPT",
    "Loaded",
    "SourceError",
    "client",
    "crashes",
    "recalls",
]
