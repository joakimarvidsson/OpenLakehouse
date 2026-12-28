"""Download FoodData Central of the US Department of Agriculture: public domain (CC0), without a key for the files.

Each set of foods is an archive with its date in the name. Two of the three sets get new archives, in April and October
or every two years, so the page with the links says which is the newest. The packaged foods of the makers (450 MB) are
not read: they are what the labels say, and not measured."""

from __future__ import annotations

import csv
import io
import re
import time
import zipfile
from typing import NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask

WHO = "FoodData Central"
# Name in the link: the kind of food that is read
SETS = {"foundation": "foundation_food", "sr_legacy": "sr_legacy_food", "survey": "survey_fndds_food"}
_LINK = re.compile(
    r'href="([^"]*FoodData_Central_(foundation|sr_legacy|survey)_food_csv_(?:%20| )?(\d{4}-\d{2}(?:-\d{2})?)\.zip)"'
)
FOOD = ("fdc_id", "description", "category", "published")
NUTRIENT = ("fdc_id", "nutrient_id", "amount")
DOWNLOADS = 8  # the address is two servers, and one had an old copy with half of the files for weeks
PORTION = ("fdc_id", "seq_num", "amount", "unit", "description", "modifier", "grams")


class IncompleteError(SourceError):
    """The archive can be read, but a file is not in it."""


class Archive(NamedTuple):
    kind: str
    name: str
    url: str


def newest(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[Archive]:
    """The newest archive of each set of foods."""
    page = ask(http, url, f"the list of files of {WHO}", wait_s, follow_redirects=True)
    found: dict[str, tuple[str, str]] = {}
    for link, kind, day in _LINK.findall(page.text):
        found[kind] = max(found.get(kind, ("", "")), (day, link))
    if missing := sorted(set(SETS) - set(found)):
        raise SourceError(f"The list of files of {WHO} has no archive any more for: {', '.join(missing)}")
    return [Archive(SETS[kind], found[kind][1].rsplit("/", 1)[1], str(page.url.join(found[kind][1]))) for kind in SETS]


def _table(z: zipfile.ZipFile, name: str, columns: tuple[str, ...]) -> list[tuple[str, ...]]:
    member = next((n for n in z.namelist() if n.rsplit("/", 1)[-1] == name), None)
    if member is None:
        raise IncompleteError(f"it has no {name}")
    with z.open(member) as f:
        lines = csv.reader(io.TextIOWrapper(f, "utf-8-sig", newline=""))
        head = next(lines, [])
        if missing := [c for c in columns if c not in head]:
            raise SourceError(f"{name} has no column {', '.join(missing)}")
        at = [head.index(c) for c in columns]
        return [tuple(line[i] for i in at) for line in lines]


def _arrow(columns: tuple[str, ...], rows: list[tuple[str | None, ...]], archive: Archive) -> pa.Table:
    values = zip(*rows, strict=True) if rows else [()] * len(columns)
    out = pa.table({c: pa.array(v, pa.string()) for c, v in zip(columns, values, strict=True)})
    out = out.add_column(0, "food_set", pa.repeat(archive.kind, len(rows)))
    return out.add_column(0, "file", pa.repeat(archive.name, len(rows)))


def read(http: httpx.Client, archive: Archive, wait_s: float = 1.0) -> dict[str, pa.Table]:
    """Foods, amounts of nutrients and portions, as delivered. An incomplete archive is asked for again."""
    for left in reversed(range(DOWNLOADS)):
        content = ask(http, archive.url, f"{archive.name} of {WHO}", wait_s, follow_redirects=True).content
        try:
            return _read(content, archive)
        except IncompleteError as e:
            if not left:
                raise SourceError(f"{archive.name} of {WHO} is not complete: {e}") from e
            time.sleep(wait_s)
        except (zipfile.BadZipFile, SourceError, UnicodeDecodeError, csv.Error, IndexError) as e:
            raise SourceError(f"{archive.name} of {WHO} has another form than before: {e}") from e
    raise AssertionError("not reached")


def _read(content: bytes, archive: Archive) -> dict[str, pa.Table]:
    """Samples of the laboratory are left out."""
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        survey = archive.kind == "survey_fndds_food"
        if survey:
            groups = dict(
                _table(z, "wweia_food_category.csv", ("wweia_food_category", "wweia_food_category_description"))
            )
        else:
            groups = dict(_table(z, "food_category.csv", ("id", "description")))
        foods = [
            (food, name, groups.get(group), day)
            for food, kind, name, group, day in _table(
                z, "food.csv", ("fdc_id", "data_type", "description", "food_category_id", "publication_date")
            )
            if kind == archive.kind
        ]
        if archive.kind == "foundation_food":  # foods that were analyzed again are in food.csv twice
            current = {i for (i,) in _table(z, "foundation_food.csv", ("fdc_id",))}
            foods = [f for f in foods if f[0] in current]
        kept = {f[0] for f in foods}
        # The survey has the older numbers of the nutrients
        numbers = {nbr: i for i, nbr in _table(z, "nutrient.csv", ("id", "nutrient_nbr")) if nbr} if survey else {}
        amounts = [
            (food, numbers.get(nutrient, nutrient), amount)
            for food, nutrient, amount in _table(z, "food_nutrient.csv", NUTRIENT)
            if food in kept
        ]
        units = dict(_table(z, "measure_unit.csv", ("id", "name")))
        portions = [
            (food, seq, amount or None, units.get(unit), text or None, more or None, grams)
            for food, seq, amount, unit, text, more, grams in _table(
                z,
                "food_portion.csv",
                (
                    "fdc_id",
                    "seq_num",
                    "amount",
                    "measure_unit_id",
                    "portion_description",
                    "modifier",
                    "gram_weight",
                ),
            )
            if food in kept
        ]
    if not foods or not amounts:
        raise SourceError("it has no foods")
    return {
        "food": _arrow(FOOD, foods, archive),
        "nutrient": _arrow(NUTRIENT, amounts, archive),
        "portion": _arrow(PORTION, portions, archive),
    }
