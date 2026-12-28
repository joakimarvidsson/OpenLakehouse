"""Download the O*NET database of the US Department of Labor, and what the Anthropic Economic Index says about the same
occupations and tasks. Both are published under CC BY 4.0, as files without a key.

O*NET has a new version every quarter, with its number in the name of the archive, and its page says which is the
newest. The measures of AI use are in a folder for each month in which they were made."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask

WHO = "O*NET"
WHO_AI = "the Anthropic Economic Index"
_LINK = re.compile(r'"([^"]*/db_(\d+)_(\d+)_csv\.zip)"')
_TREE = "/api/datasets/Anthropic/EconomicIndex/tree/main/labor_market_impacts"
_FILE = "/datasets/Anthropic/EconomicIndex/resolve/main/"
_CODE = {"O*NET-SOC Code": "occupation_code"}
_RATING = {
    **_CODE,
    "Element ID": "element_id",
    "Element Name": "element",
    "Scale ID": "scale",
    "Data Value": "value",
    "Recommend Suppress": "suppress",
    "Not Relevant": "not_relevant",
}
# Bronze table: files of the archive, and the columns that are read with the names they get
ONET: dict[str, tuple[tuple[str, ...], dict[str, str]]] = {
    "occupation": (("occupation_data",), {**_CODE, "Title": "title", "Description": "description"}),
    "job_zone": (("job_zones",), {**_CODE, "Job Zone": "job_zone"}),
    "element": (
        ("content_model_reference",),
        {"Element ID": "element_id", "Element Name": "element", "Description": "description"},
    ),
    "rating": (("essential_skills", "transferable_skills", "knowledge", "abilities", "work_activities"), _RATING),
    "education": (
        ("education",),
        {**_CODE, "Scale ID": "scale", "Category": "category", "Data Value": "value"},
    ),
    "task": (("task_statements",), {**_CODE, "Task ID": "task_id", "Task": "task", "Task Type": "task_type"}),
    "task_rating": (
        ("task_ratings",),
        {**_CODE, "Task ID": "task_id", "Scale ID": "scale", "Data Value": "value"},
    ),
    "software": (
        ("software_skills",),
        {
            **_CODE,
            "Workplace Example": "software",
            "Element Name": "category",
            "Hot Technology": "hot",
            "In Demand": "in_demand",
        },
    ),
    "related": (
        ("related_occupations",),
        {**_CODE, "Related O*NET-SOC Code": "related_code", "Relatedness Tier": "tier", "Index": "position"},
    ),
    "job_title": (("job_titles",), {**_CODE, "Job Title": "job_title"}),
}
# Only the average of the frequency would be needed, and its seven lines for each task are most of the file
_KEPT = {"task_rating": ("scale", {"IM", "RT"})}
AI: dict[str, tuple[str, dict[str, str]]] = {
    "ai_occupation": ("job_exposure.csv", {"occ_code": "soc_code", "observed_exposure": "exposure"}),
    "ai_task": ("task_penetration.csv", {"task": "task", "penetration": "coverage"}),
}
ROBOTS = (
    "robot_exposure/robot_exposure_occupations.csv",
    {"onetsoc_code": "occupation_code", "robot_exposure_index": "exposure"},
)
COLUMNS: dict[str, tuple[str, ...]] = {
    **{name: tuple(columns.values()) for name, (_, columns) in ONET.items()},
    **{name: tuple(columns.values()) for name, (_, columns) in AI.items()},
    "robot_occupation": tuple(ROBOTS[1].values()),
}


class Version(NamedTuple):
    onet: str  # 31.1
    url: str
    ai: str  # 2026_12


def newest(http: httpx.Client, page_url: str, ai_url: str, wait_s: float = 1.0) -> Version:
    page = ask(http, page_url, f"the page of {WHO}", wait_s, follow_redirects=True)
    links = [(int(major), int(minor), link) for link, major, minor in _LINK.findall(page.text)]
    if not links:
        raise SourceError(f"The page of {WHO} has no archive of CSV files any more")
    major, minor, link = max(links)
    tree = ask(http, ai_url + _TREE, f"the list of files of {WHO_AI}", wait_s, follow_redirects=True)
    try:
        months = [f["path"].rsplit("/", 1)[1] for f in tree.json() if f["type"] == "directory"]
    except (ValueError, KeyError, TypeError, IndexError) as e:
        raise SourceError(f"The list of files of {WHO_AI} has another form than before: {e}") from e
    months = [m for m in months if re.fullmatch(r"\d{4}_\d{2}", m)]
    if not months:
        raise SourceError(f"The list of files of {WHO_AI} has no month any more")
    return Version(f"{major}.{minor}", str(page.url.join(link)), max(months))


def _rows(text: io.TextIOBase, name: str, columns: dict[str, str]) -> list[tuple[str | None, ...]]:
    lines = csv.reader(text)
    head = next(lines, [])
    if missing := [c for c in columns if c not in head]:
        raise SourceError(f"{name} has no column {', '.join(missing)}")
    at = [head.index(c) for c in columns]
    return [tuple(line[i].strip() or None for i in at) for line in lines if line]


def _table(name: str, rows: list[tuple[str | None, ...]], files: list[str], version: str) -> pa.Table:
    if not rows:
        raise SourceError(f"{name} is empty")
    out = pa.table({c: pa.array(v, pa.string()) for c, v in zip(COLUMNS[name], zip(*rows, strict=True), strict=True)})
    out = out.add_column(0, "file", pa.array(files, pa.string()))
    return out.add_column(0, "version", pa.repeat(version, len(rows)))


def read_onet(http: httpx.Client, version: Version, wait_s: float = 1.0) -> dict[str, pa.Table]:
    content = ask(http, version.url, f"{WHO} {version.onet}", wait_s, follow_redirects=True).content
    out = {}
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            members = {n.rsplit("/", 1)[-1]: n for n in z.namelist()}
            for name, (files, columns) in ONET.items():
                rows, origin = [], []
                for file in files:
                    if f"{file}.csv" not in members:
                        raise SourceError(f"it has no {file}.csv")
                    with z.open(members[f"{file}.csv"]) as f:
                        part = _rows(io.TextIOWrapper(f, "utf-8-sig", newline=""), f"{file}.csv", columns)
                    if name in _KEPT:
                        column, values = _KEPT[name]
                        at = list(columns.values()).index(column)
                        part = [r for r in part if r[at] in values]
                    rows += part
                    origin += [file] * len(part)
                out[name] = _table(name, rows, origin, version.onet)
    except (zipfile.BadZipFile, SourceError, UnicodeDecodeError, csv.Error, IndexError) as e:
        raise SourceError(f"{WHO} {version.onet} has another form than before: {e}") from e
    return out


def read_ai(http: httpx.Client, version: Version, ai_url: str, wait_s: float = 1.0) -> dict[str, pa.Table]:
    out = {}
    files = {name: (f"labor_market_impacts/{version.ai}/{file}", columns) for name, (file, columns) in AI.items()}
    for name, (path, columns) in {**files, "robot_occupation": ROBOTS}.items():
        answer = ask(http, ai_url + _FILE + path, f"{path} of {WHO_AI}", wait_s, follow_redirects=True)
        try:
            rows = _rows(io.StringIO(answer.content.decode("utf-8-sig"), newline=""), path, columns)
            out[name] = _table(name, rows, [path] * len(rows), version.ai)
        except (SourceError, UnicodeDecodeError, csv.Error, IndexError) as e:
            raise SourceError(f"{path} of {WHO_AI} has another form than before: {e}") from e
    return out
