"""Load the tables of Epoch AI about AI models, chips, data centers and companies. They are free to use with credit
(CC BY 4.0) and need no key.

The archive of benchmarks also holds results of other projects, each with a licence of its own. Their files end in
``_external.csv`` and are never read. What is loaded is what Epoch AI measured or estimated itself."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterator

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client

WHO = "Epoch AI"
EXTERNAL = "_external.csv"
METADATA = "benchmark_data/benchmark_metadata.csv"
# File → columns that the pipeline reads. An archive is named like the folder of its files.
COLUMNS: dict[str, tuple[str, ...]] = {
    "ai_models/all_ai_models.csv": (
        "Model",
        "Domain",
        "Task",
        "Organization",
        "Publication date",
        "Link",
        "Citations",
        "Notability criteria",
        "Active parameters",
        "Parameters",
        "Training compute (FLOP)",
        "Training compute lower bound",
        "Training compute upper bound",
        "Training compute estimation method",
        "Training dataset size (total)",
        "Training time (hours)",
        "Training hardware",
        "Hardware quantity",
        "Training chip-hours",
        "Training power draw (W)",
        "Training compute cost (2023 USD)",
        "Finetune compute (FLOP)",
        "Confidence",
        "Model accessibility",
        "Open model weights?",
        "Training code accessibility",
        "Country (of organization)",
        "Organization categorization",
        "Base model",
        "Frontier model",
        "Hugging Face developer id",
        "Last modified",
    ),
    "ml_hardware.csv": (
        "Hardware name",
        "Manufacturer",
        "Type",
        "Release date",
        "Release price (USD)",
        "Max performance",
        "FP32 (single precision) performance (FLOP/s)",
        "Tensor-FP16/BF16 performance (FLOP/s)",
        "INT8 performance (OP/s)",
        "Memory (bytes)",
        "Memory bandwidth (byte/s)",
        "TDP (W)",
        "Foundry",
        "Process size (nm)",
        "Transistors (millions)",
        "Link to datasheet",
    ),
    "gpu_clusters.csv": (
        "Name",
        "Status",
        "Certainty",
        "H100 equivalents",
        "Chip type (primary)",
        "Total number of AI chips",
        "Country",
        "Owner",
        "Users",
        "Sector",
        "First Operational Date",
        "Power Capacity (MW)",
        "Hardware Cost",
        "Location",
        "latitude",
        "longitude",
    ),
    "benchmark_data/model_metadata.csv": (
        "model_version",
        "model_group",
        "date",
        "display_name",
        "organization",
        "country",
        "accessibility",
    ),
    METADATA: ("benchmark", "source_file", "random_baseline", "score_ceiling", "release_date", "superseded_by"),
    "benchmark_data/epoch_capabilities_index/eci_scores.csv": (
        "Model",
        "eci",
        "eci_ci_low",
        "eci_ci_high",
        "date",
        "Organization",
        "Country (of organization)",
        "Model accessibility",
    ),
    "data_centers/data_centers.csv": (
        "Name",
        "Owner",
        "Users",
        "Project",
        "Investors",
        "Energy companies",
        "Current chip types",
        "Country",
        "Address",
    ),
    "data_centers/data_center_timelines.csv": (
        "Data center",
        "Date",
        "Construction status",
        "Buildings operational",
        "IT power (MW)",
        "Power (MW)",
        "H100 equivalents",
        "Total capital cost (2025 USD billions)",
    ),
    "data_centers/chip_types.csv": ("Name", "ML Hardware (linked)", "Designer", "H100e"),
    "ai_chip_sales/timelines_by_chip.csv": (
        "Chip manufacturer",
        "Chip type",
        "Start date",
        "End date",
        "Incomplete",
        "Number of Units",
        "Number of Units (5th percentile)",
        "Number of Units (95th percentile)",
        "Compute estimate in H100e (median)",
        "H100e (5th percentile)",
        "H100e (95th percentile)",
        "Total TDP (W)",
        "Cost Estimate (USD)",
    ),
    "ai_companies/ai_companies.csv": ("Name", "Founding date", "Total equity funding"),
    "ai_companies/ai_companies_revenue_reports.csv": (
        "Company",
        "Date",
        "Annualized revenue (USD)",
        "Annualized revenue type",
        "Scope",
        "Confidence",
        "Source 1",
    ),
    "ai_companies/ai_companies_staff_reports.csv": (
        "Company",
        "Date",
        "Staff count",
        "Type",
        "Confidence",
        "Source 1",
    ),
    "ai_companies/ai_companies_usage_reports.csv": (
        "Company",
        "Date",
        "Active users",
        "Active users time period",
        "Daily tokens",
        "Product",
        "Confidence",
        "Source 1",
    ),
    "ai_companies/ai_companies_funding_rounds.csv": (
        "Company",
        "Close date",
        "Status",
        "Funding (equity)",
        "Funding (debt)",
        "Valuation (post-money)",
        "Type",
        "Confidence",
        "Source 1",
    ),
}
# Runs of a benchmark, one file for each
RUN = ("Model version", "mean_score", "Best score (across scorers)", "stderr", "Started at")
# Never stored: names of people who wrote a paper or changed a row.
PEOPLE = {"Authors", "Last Modified By"}
# Archives that have another address than their name
ADDRESS = {"data_centers": "data_centers/data_centers"}
FILES = tuple(dict.fromkeys(name.split("/")[0] if "/" in name else name for name in COLUMNS))


def _rows(name: str, body: bytes, wanted: tuple[str, ...]) -> list[dict[str, str]]:
    try:
        reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""))
        lost = set(wanted) - set(reader.fieldnames or ())
        if lost:
            raise SourceError(f"The file {name} of {WHO} has no column {', '.join(sorted(lost))}")
        rows = [{k: v for k, v in r.items() if k and v and k not in PEOPLE} for r in reader]
    except (UnicodeDecodeError, csv.Error) as e:
        raise SourceError(f"The file {name} of {WHO} is no table: {e}") from e
    if not rows:
        raise SourceError(f"The file {name} of {WHO} has no rows")
    return rows


def tables(http: httpx.Client, url: str, wait_s: float = 1.0) -> Iterator[tuple[str, list[dict[str, str]]]]:
    """Each file by name with its rows. A value that is empty is not there."""
    csv.field_size_limit(10_000_000)  # Some notes are longer than what Python reads by default.
    for part in FILES:
        whole = part.endswith(".csv")
        body = ask(http, f"{url}/{part}" if whole else f"{url}/{ADDRESS.get(part, part)}.zip", WHO, wait_s).content
        if whole:
            yield part, _rows(part, body, COLUMNS[part])
            continue
        try:
            z = zipfile.ZipFile(io.BytesIO(body))
        except zipfile.BadZipFile as e:
            raise SourceError(f"{part}.zip of {WHO} is no archive") from e
        there, runs = set(z.namelist()), []
        for name in (n for n in COLUMNS if n.startswith(f"{part}/")):
            inner = name.removeprefix(f"{part}/")
            if inner not in there:
                raise SourceError(f"{part}.zip of {WHO} has no file {inner}")
            rows = _rows(name, z.read(inner), COLUMNS[name])
            yield name, rows
            if name == METADATA:
                runs = [r["source_file"] for r in rows if r.get("source_file")]
        for inner in runs:
            if not inner.endswith(EXTERNAL):
                if inner not in there:
                    raise SourceError(f"{part}.zip of {WHO} has no file {inner}")
                yield f"{part}/{inner}", _rows(inner, z.read(inner), RUN)


__all__ = ["COLUMNS", "METADATA", "RUN", "SourceError", "client", "tables"]
