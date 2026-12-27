"""Download what Medicare and Medicaid spend, from the open data site of the US Centers for Medicare & Medicaid Services
(CMS): works of the US government, without a key.

The catalogue of the site names the newest file of each dataset. Three datasets have the spending on each drug in the
last five years, one that of the last quarters, and one the payments for the care of people in each state and county.
Two things are left out on purpose: the text on what a drug is used for, which another company wrote, and the codes of
procedures, some of which belong to the American Medical Association."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import NamedTuple

import duckdb
import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

CATALOGUE = "data.json"
WHO = "the open data site of Medicare"
PART_D, PART_B, MEDICAID = "Medicare Part D", "Medicare Part B", "Medicaid"
RECENT, REGIONS = "recent", "regions"
DATASETS = {
    PART_D: "Medicare Part D Spending by Drug",
    PART_B: "Medicare Part B Spending by Drug",
    MEDICAID: "Medicaid Spending by Drug",
    RECENT: "Medicare Quarterly Part D Spending by Drug",
    REGIONS: "Medicare Geographic Variation - by National, State & County",
}
TITLE = re.compile(r"^(.+) : (\d{4})-\d\d-\d\d$")

# Kinds of care: our name, then the columns of the payments, of the same at national prices, and of the people who
# had it. Together they are the whole.
SERVICES: dict[str, tuple[str, str, str | None]] = {
    name: (f"{code}_MDCR_PYMT_AMT", f"{code}_MDCR_STDZD_PYMT_AMT", f"BENES_{people}_CNT")
    for name, code, people in (
        ("hospital stays", "IP", "IP_CVRD_STAY"),
        ("hospital outpatient care", "OP", "OP"),
        ("surgery centers", "ASC", "ASC"),
        ("skilled nursing facilities", "SNF", "SNF"),
        ("rehabilitation hospitals", "IRF", "IRF"),
        ("long-term care hospitals", "LTCH", "LTCH"),
        ("care at home", "HH", "HH"),
        ("hospice", "HOSPC", "HOSPC"),
        ("visits to doctors", "EM", "EM"),
        ("procedures", "PRCDRS", "PRCDRS"),
        ("lab and other tests", "TESTS", "TESTS"),
        ("imaging", "IMGNG", "IMGNG"),
        ("medical equipment", "DME", "DME"),
        ("dialysis", "OP_DLYS", "OP_DLYS"),
        ("community and rural clinics", "FQHC_RHC", "FQHC_RHC"),
        ("ambulances", "AMBLNC", "AMBLNC"),
        ("drugs given by doctors", "TRTMNTS", "TRTMNTS"),
    )
} | {"other services": ("PTB_OTHR_SRVCS_MDCR_PYMT_AMT", "PTB_OTHR_SRVCS_MDCR_STDZD_PYMT", None)}
REGION_COLUMNS = (
    "YEAR",
    "BENE_GEO_LVL",
    "BENE_GEO_DESC",
    "BENE_GEO_CD",
    "BENE_AGE_LVL",
    "BENES_TOTAL_CNT",
    "BENES_OM_CNT",
    "BENES_MA_CNT",
    "BENE_AVG_AGE",
    "BENE_FEML_PCT",
    "BENE_DUAL_PCT",
    "TOT_MDCR_PYMT_AMT",
    "TOT_MDCR_STDZD_PYMT_AMT",
    "IP_CVRD_STAYS_PER_1000_BENES",
    "ACUTE_HOSP_READMSN_PCT",
    "ER_VISITS_PER_1000_BENES",
    *(column for columns in SERVICES.values() for column in columns if column),
)
DRUG_COLUMNS = (
    "drug",
    "generic_name",
    "maker",
    "period",
    "spending",
    "units",
    "claims",
    "people",
    "unit_price",
    "doubtful",
)


class File(NamedTuple):
    dataset: str  # a key of DATASETS
    edition: int  # the newest year that it has
    path: str

    @property
    def part(self) -> str:
        return f"{self.dataset} {self.edition}"


def files(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[File]:
    """The newest file of each dataset. A dataset that is missing is an error."""
    try:
        listed = ask(http, f"{url}/{CATALOGUE}", f"the catalogue of {WHO}", wait_s, follow_redirects=True).json()
        found: dict[str, File] = {}
        for entry in listed["dataset"]:
            if not (m := TITLE.match(str(entry.get("title")))):
                continue
            for dataset, title in DATASETS.items():
                if m[1] != title or (dataset in found and found[dataset].edition >= int(m[2])):
                    continue
                for link in (str(d.get("downloadURL") or "") for d in entry.get("distribution") or ()):
                    if link.lower().endswith(".csv"):
                        found[dataset] = File(dataset, int(m[2]), httpx.URL(link).raw_path.decode())
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"The catalogue of {WHO} has another format: {type(e).__name__} {str(e)[:200]}") from e
    if missing := [title for dataset, title in DATASETS.items() if dataset not in found]:
        raise SourceError(f"The catalogue of {WHO} has no file for: {', '.join(missing)}")
    return [found[dataset] for dataset in DATASETS]


def _drug_years(columns: list[str], maker: bool) -> str:
    """One row for each drug, maker and year. The files have a group of columns for each year."""
    years = sorted(int(c.removeprefix("Tot_Spndng_")) for c in columns if re.fullmatch(r"Tot_Spndng_\d{4}", c))
    if not years:
        raise SourceError("it has no columns with the spending of a year")
    price = next((c[:-4] for c in columns if re.match(r"Avg_\w+Dsg_Unt_.*\d{4}$", c)), "Avg_Spnd_Per_Dsg_Unt_")
    people = "Tot_Benes_{year}" if f"Tot_Benes_{years[-1]}" in columns else "NULL::VARCHAR"
    return " UNION ALL ".join(
        f"SELECT Brnd_Name AS drug, Gnrc_Name AS generic_name, {'Mftr_Name' if maker else 'NULL::VARCHAR'} AS maker, "  # noqa: S608
        f"'{y}' AS period, Tot_Spndng_{y} AS spending, Tot_Dsg_Unts_{y} AS units, Tot_Clms_{y} AS claims, "
        f"{people.format(year=y)} AS people, {price}{y} AS unit_price, Outlier_Flag_{y} AS doubtful FROM file"
        for y in years
    )


_RECENT = (
    "SELECT Brnd_Name AS drug, Gnrc_Name AS generic_name, Mftr_Name AS maker, Year AS period, Tot_Spndng AS spending, "
    "NULL::VARCHAR AS units, Tot_Clms AS claims, Tot_Benes AS people, NULL::VARCHAR AS unit_price, "
    "NULL::VARCHAR AS doubtful FROM file"
)


def rows(http: httpx.Client, url: str, file: File, wait_s: float = 1.0) -> pa.Table:
    """The rows of a file as text: for drugs the DRUG_COLUMNS, for places the REGION_COLUMNS in small letters."""
    what = f"the file {file.path.rsplit('/', 1)[-1]} of {WHO}"
    body = ask(http, url + file.path, what, wait_s, follow_redirects=True).content
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "file.csv"
        saved.write_bytes(body)
        con = duckdb.connect()
        try:
            con.execute(
                "CREATE TEMP TABLE file AS SELECT * FROM "
                "read_csv(?, all_varchar = true, header = true, delim = ',', quote = '\"', escape = '\"')",
                [str(saved)],
            )
            columns = [c[0] for c in con.sql("SELECT * FROM file LIMIT 0").description]
            if file.dataset == REGIONS:
                query = f"SELECT {', '.join(f'{c} AS {c.lower()}' for c in REGION_COLUMNS)} FROM file"  # noqa: S608
            elif file.dataset == RECENT:
                query = _RECENT
            else:
                query = _drug_years(columns, maker=file.dataset != PART_B)
            return con.sql(query).to_arrow_table()
        except (duckdb.Error, SourceError) as e:
            raise SourceError(f"{what} has another format: {str(e)[:300]}") from e


__all__ = [
    "DATASETS",
    "DRUG_COLUMNS",
    "MEDICAID",
    "PART_B",
    "PART_D",
    "RECENT",
    "REGIONS",
    "REGION_COLUMNS",
    "SERVICES",
    "File",
    "SourceError",
    "client",
    "files",
    "rows",
]
