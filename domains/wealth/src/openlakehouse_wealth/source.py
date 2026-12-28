"""Download the Distributional Financial Accounts of the Federal Reserve: one archive of small files, without a key.

The Board writes it anew each quarter, and corrects the past when there is a new survey, so all of it is read."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask

WHO = "the Distributional Financial Accounts of the Federal Reserve"
# Name in the archive: what the households are grouped by
GROUPINGS = {
    "networth": "wealth",
    "income": "income",
    "age": "age",
    "generation": "generation",
    "education": "education",
    "race": "race",
}
FILE = "dfa-{name}-levels-detail.csv"
_QUARTER = re.compile(r"^\d{4}:Q[1-4]$")


class Archive(NamedTuple):
    digest: str
    content: bytes


def download(http: httpx.Client, url: str, wait_s: float = 1.0) -> Archive:
    content = ask(http, url, WHO, wait_s, follow_redirects=True).content
    return Archive(hashlib.sha256(content).hexdigest(), content)


def rows(archive: Archive) -> pa.Table:
    """Each figure of the files as delivered: grouping, quarter, group, measure and value."""
    out: dict[str, list[str]] = {k: [] for k in ("file", "grouping", "quarter", "category", "measure", "value")}
    try:
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            texts = {name: z.read(FILE.format(name=name)).decode("utf-8-sig") for name in GROUPINGS}
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as e:
        raise SourceError(f"The archive of {WHO} has another form than before: {e}") from e
    for name, text in texts.items():
        file = FILE.format(name=name)
        lines = csv.reader(io.StringIO(text))
        head = next(lines, [])
        if head[:2] != ["Date", "Category"]:
            raise SourceError(f"{file} of {WHO} does not begin with the columns Date and Category")
        for line in lines:
            if len(line) != len(head) or not _QUARTER.match(line[0]):
                raise SourceError(f"{file} of {WHO} has a line that is no quarter: {line[:3]}")
            for measure, value in zip(head[2:], line[2:], strict=True):
                for k, v in zip(out, (file, GROUPINGS[name], line[0], line[1], measure, value.strip()), strict=True):
                    out[k].append(v)
    return pa.table(out)
