"""Every series of a dataset of the US Office of Financial Research (OFR), with its description. No key. Its work has no
copyright; it asks for credit."""

from __future__ import annotations

import json
from typing import NamedTuple

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

WHAT = "the OFR's data"
# Dataset and the part of the service that has it: the Hedge Fund Monitor and the Short-term Funding Monitor.
DATASETS = {"fpf": "hf/v1", "repo": "v1", "mmf": "v1"}


class Series(NamedTuple):
    dataset: str
    mnemonic: str
    name: str
    notes: str
    unit: str
    values: list[tuple[str, float | None]]  # day and value; nothing where a number would tell too much about one fund


def dataset(http: httpx.Client, url: str, name: str, wait_s: float = 1.0) -> list[Series]:
    text = get_text(http, f"{url}/{DATASETS[name]}/series/dataset", {"dataset": name}, WHAT, wait_s)
    try:
        out = []
        for mnemonic, found in json.loads(text)["timeseries"].items():
            about = found["metadata"]
            out.append(
                Series(
                    name,
                    str(mnemonic),
                    " ".join(str(about["description"]["name"]).split()),
                    str(about["description"].get("notes") or ""),
                    str(about["unit"].get("name") or ""),
                    [
                        (str(day), None if value is None else float(value))
                        for day, value in found["timeseries"]["aggregation"]
                    ],
                )
            )
        return out
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"{WHAT} have a format that this pipeline does not know: {text[:200]!r}") from e


__all__ = ["DATASETS", "Series", "SourceError", "client", "dataset"]
