"""Download four data sets of the Centers for Disease Control and Prevention (CDC) from data.cdc.gov: public domain,
without a key. A data set that did not change is not sent again."""

from __future__ import annotations

import datetime as dt
import re
import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

WHO = "the Centers for Disease Control and Prevention"
# PLACES has a new data set each year. This is how the one for counties is called.
_RELEASE = re.compile(r"^PLACES: Local Data for Better Health, County Data,? (20\d\d) release$")
ALL_ROWS = "$limit=5000000&$order=:id"


class Kind(NamedTuple):
    id: str | None  # of the data set, None: the newest release of PLACES
    columns: str


KINDS: dict[str, Kind] = {
    "county_measures": Kind(
        None,
        "year stateabbr statedesc locationname locationid category measure measureid short_question_text "
        "data_value_unit datavaluetypeid data_value low_confidence_limit high_confidence_limit data_value_footnote "
        "totalpopulation totalpop18plus geolocation",
    ),
    "overdoses": Kind(
        "xkb8-kh2a",
        "state state_name year month period indicator data_value predicted_value percent_complete "
        "percent_pending_investigation footnote",
    ),
    "county_overdoses": Kind(
        "gb4e-yj24",
        "data_as_of year month st_abbrev state_name countyname fips provisional_drug_overdose footnote "
        "percentage_of_records_pending",
    ),
    "death_rates": Kind(
        "489q-934x",
        "year_and_quarter time_period cause_of_death rate_type unit rate_overall rate_sex_female rate_sex_male "
        "rate_age_1_4 rate_age_5_14 rate_age_15_24 rate_age_25_34 rate_age_35_44 rate_age_45_54 rate_age_55_64 "
        "rate_65_74 rate_age_75_84 rate_age_85_plus rate_alaska rate_alabama rate_arkansas rate_arizona "
        "rate_california rate_colorado rate_connecticut rate_district_of_columbia rate_delaware rate_florida "
        "rate_georgia rate_hawaii rate_iowa rate_idaho rate_illinois rate_indiana rate_kansas rate_kentucky "
        "rate_louisiana rate_massachusetts rate_maryland rate_maine rate_michigan rate_minnesota rate_missouri "
        "rate_mississippi rate_montana rate_north_carolina rate_north_dakota rate_nebraska rate_new_hampshire "
        "rate_new_jersey rate_new_mexico rate_nevada rate_new_york rate_ohio rate_oklahoma rate_oregon "
        "rate_pennsylvania rate_rhode_island rate_south_carolina rate_south_dakota rate_tennessee rate_texas "
        "rate_utah rate_virginia rate_vermont rate_washington rate_wisconsin rate_west_virginia rate_wyoming",
    ),
}


class Loaded(NamedTuple):
    dataset: str  # its id, and for PLACES the release
    version: str  # when it was changed
    rows: pa.Table


def newest_release(http: httpx.Client, url: str, wait_s: float = 1.0) -> tuple[str, int]:
    """Id and year of the newest release of PLACES for counties."""
    r = ask(
        http,
        f"{url}/api/catalog/v1",
        f"the list of data sets of {WHO}",
        wait_s,
        params={"q": "PLACES County Data", "search_context": "data.cdc.gov", "limit": 100},
    )
    try:
        found = [
            (int(m[1]), item["resource"]["id"])
            for item in r.json()["results"]
            if (m := _RELEASE.match(item["resource"]["name"])) and item["resource"].get("type", "dataset") == "dataset"
        ]
    except (ValueError, KeyError, TypeError) as e:
        raise SourceError(f"The list of data sets of {WHO} has another format: {str(e)[:300]}") from e
    if not found:
        raise SourceError(f"The list of data sets of {WHO} has no release of PLACES for counties any more")
    year, dataset = max(found)
    return dataset, year


def load(
    http: httpx.Client, url: str, kind: str, known: tuple[str, str] | None = None, wait_s: float = 1.0
) -> Loaded | None:
    """A data set as text, or nothing when it is still the ``known`` one: its name and version."""
    details = KINDS[kind]
    name = dataset = details.id or ""
    if details.id is None:
        dataset, year = newest_release(http, url, wait_s)
        name = f"{dataset} {year}"
    r = ask(
        http,
        f"{url}/resource/{dataset}.csv?{ALL_ROWS}",
        f"the data set {name} of {WHO}",
        wait_s,
        (200, 304),
        follow_redirects=True,
        headers={"If-Modified-Since": known[1]} if known and known[0] == name else None,
    )
    if r.status_code == 304:
        return None
    version = r.headers.get("last-modified") or dt.datetime.now(dt.UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    if known == (name, version):
        return None
    columns = ", ".join(f"nullif(trim({c}), '') AS {c}" for c in details.columns.split())
    try:
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "file.csv"
            saved.write_bytes(r.content)
            rows = (
                duckdb.connect()
                .sql(
                    f"SELECT {columns} FROM read_csv(?, header = true, delim = ',', quote = '\"', all_varchar = true)",  # noqa: S608
                    params=[str(saved)],
                )
                .to_arrow_table()
            )
    except duckdb.Error as e:
        raise SourceError(f"The data set {name} of {WHO} has another format: {str(e)[:300]}") from e
    if not rows.num_rows:
        raise SourceError(f"The data set {name} of {WHO} has no rows")
    return Loaded(name, version, rows)


__all__ = ["KINDS", "Loaded", "SourceError", "client", "load", "newest_release"]
