"""Download the Refugee Population Statistics Database of the UN Refugee Agency (UNHCR): CC BY 4.0, without a key.

Each of the four lists comes as one zip file with all years since 1951. The lists of two other organizations that the
same service has, the IDMC and UNRWA, are not under that licence and are not loaded."""

from __future__ import annotations

import csv
import hashlib
import io
import zipfile
from importlib.resources import files
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client
from pyarrow import csv as arrow_csv

WHO = "the UN Refugee Agency"
FIRST_YEAR = 1951
_PLACES = {
    "Year": "year",
    "Country of origin": "origin",
    "Country of origin (ISO)": "origin_code",
    "Country of asylum": "asylum",
    "Country of asylum (ISO)": "asylum_code",
}
_STAGE = {"Authority": "authority", "Stage of procedure": "stage", "Cases / Persons": "counted"}


class List(NamedTuple):
    path: str
    columns: dict[str, str]  # in the file, and here


LISTS = {
    "population": List(
        "population",
        _PLACES
        | {
            "Refugees under UNHCR's mandate": "refugees",
            "Asylum-seekers": "asylum_seekers",
            "Returned refugees": "returned_refugees",
            "IDPs of concern to UNHCR": "displaced_inside",
            "Returned IDPss": "returned_inside",
            "Stateless persons": "stateless",
            "Others of concern": "others_of_concern",
            "Other people in need of international protection": "others_in_need",
            "Host Community": "host_community",
        },
    ),
    "applications": List(
        "asylum-applications", _PLACES | _STAGE | {"Application type": "application_type", "applied": "applied"}
    ),
    "decisions": List(
        "asylum-decisions",
        _PLACES
        | _STAGE
        | {
            "Recognized decisions": "recognized",
            "Complementary protection": "other_protection",
            "Rejected decisions": "rejected",
            "Otherwise closed": "closed",
            "Total decisions": "decisions",
        },
    ),
    "solutions": List(
        "solutions",
        _PLACES
        | {
            "Returned refugees": "returned_refugees",
            "Resettlement arrivals": "resettled",
            "Naturalisation": "naturalised",
            "Returned IDPss": "returned_inside",
        },
    ),
}


def load(http: httpx.Client, url: str, name: str, last_year: int, wait_s: float = 1.0) -> tuple[str, pa.Table]:
    """The rows of a list as text, and what identifies this edition of it. The zip file is made anew for each
    question, so the edition is told by the rows in it."""
    path, columns = LISTS[name]
    what = f"the list {path} of {WHO}"
    params = {"download": "true", "yearFrom": FIRST_YEAR, "yearTo": last_year, "coo_all": "true", "coa_all": "true"}
    content = ask(http, f"{url}/{path}/", what, wait_s, params=params, follow_redirects=True).content
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            body = z.read(f"{path}.csv")
        rows = arrow_csv.read_csv(
            io.BytesIO(body),
            convert_options=arrow_csv.ConvertOptions(
                column_types=dict.fromkeys(columns, pa.string()), include_columns=list(columns)
            ),
        )
    except (KeyError, pa.ArrowException, zipfile.BadZipFile) as e:
        raise SourceError(f"T{what[1:]} has another format: {str(e)[:200]}") from None
    if not rows.num_rows:
        raise SourceError(f"T{what[1:]} is empty")
    return hashlib.sha256(body).hexdigest(), rows.rename_columns(list(columns.values()))


def countries() -> list[dict[str, str | None]]:
    """Codes of UNHCR, with a short name, the code in ``gld_countries.dim_country`` and the continent. Stateless
    people and those whose origin is not known have a name and no code."""
    text = (files(__package__) / "countries.csv").read_text("utf-8")
    return [{k: v or None for k, v in row.items()} for row in csv.DictReader(text.splitlines())]


__all__ = ["LISTS", "List", "SourceError", "client", "countries", "load"]
