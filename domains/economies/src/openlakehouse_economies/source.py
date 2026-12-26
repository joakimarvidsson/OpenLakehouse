"""Ask the OECD for its key short-term indicators, consumer prices and its newest Economic Outlook, as CSV. No key. The
OECD allows any use of its data, with credit."""

from __future__ import annotations

import csv
import io
from typing import NamedTuple

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

WHAT = "the OECD's data"
_KEI = "OECD.SDD.STES,DSD_KEI@DF_KEI,"  # nothing after the comma: the newest version
# Most countries moved to a new classification of what people buy in 2026. Those that did not are in the older table.
_PRICES = "OECD.SDD.TPS,DSD_PRICES_COICOP2018@DF_PRICES_C2018_ALL,"
_PRICES_BEFORE = "OECD.SDD.TPS,DSD_PRICES@DF_PRICES_ALL,"
_INFLATION = ".M.N.CPI.PA._T+_TXCP01_NRG.N.GY"  # all goods and services, and without food and energy
_OUTLOOK = "OECD.ECO.MAD,DSD_EO@DF_EO,"
# Dataset, table of the service and which series of it. The order of the parts is that of the table.
QUESTIONS: dict[str, tuple[str, str]] = {
    "month": (
        _KEI,
        ".M.UNEMP+IRLT+IR3TIB+SHARE+CCICP+BCICP+LI+PRVM+TOVM+EX+IM+CC+H_EARN"
        ".GR+PB+PA+IX+USD+XDC_USD+PT_LF._T+_Z+C+G47.Y+_Z+AA._Z+GY",
    ),
    "quarter": (_KEI, ".Q.B1GQ_Q+P3_S1M_Q+P51G_Q+CA_GDP+ULC.GR+PT_B1GQ._T.Y.G1+GY+_Z"),
    "prices": (_PRICES, _INFLATION),
    "prices_before": (_PRICES_BEFORE, _INFLATION),
    "outlook": (
        _OUTLOOK,
        ".GDPV_ANNPCT+CPI_YTYPCT+CPIH_YTYPCT+PCORE_YTYPCT+PCP_YTYPCT+UNR+NLGQ+GGFLQ+CBGDPR+IRS+IRL.A",
    ),
}
# The service gives CSV with codes and names, "DEU: Germany", only when it is asked for by this name.
ACCEPT = "application/vnd.sdmx.data+csv; charset=utf-8; labels=both"
# What else than the measure tells the series of a table apart.
_SERIES = {
    "month": ("UNIT_MEASURE", "TRANSFORMATION"),
    "quarter": ("UNIT_MEASURE", "TRANSFORMATION"),
    "prices": ("EXPENDITURE",),
    "prices_before": ("EXPENDITURE",),
}
_PARTS = ("REF_AREA", "MEASURE", "TIME_PERIOD", "OBS_VALUE")


class Observation(NamedTuple):
    dataset: str
    table: str  # with its version, which says which Economic Outlook it is
    economy: str
    economy_name: str
    series: str  # measure, unit and how it was changed: SHARE.GR.GY. Prices: CPI._T
    period: str
    value: str


def _code(text: str) -> str:
    return text.split(":", 1)[0].strip()


def observations(http: httpx.Client, url: str, dataset: str, start_year: int, wait_s: float = 5.0) -> list[Observation]:
    table, key = QUESTIONS[dataset]
    question = {"startPeriod": str(start_year), "dimensionAtObservation": "AllDimensions"}
    text = get_text(http, f"{url}/data/{table}/{key}", question, WHAT, wait_s)
    rows = csv.reader(io.StringIO(text))
    names = [_code(n) for n in next(rows, [])]
    if missing := [p for p in ("DATAFLOW", *_PARTS) if p not in names]:
        raise SourceError(f"{WHAT} have a format that this pipeline does not know, without {', '.join(missing)}")
    at = {n: i for i, n in enumerate(names)}
    more = [at[n] for n in _SERIES.get(dataset, ()) if n in at]
    out = []
    for r in rows:
        if not (value := r[at["OBS_VALUE"]].strip()) or value == "NaN":
            continue
        area = r[at["REF_AREA"]]
        out.append(
            Observation(
                dataset,
                r[at["DATAFLOW"]],
                _code(area),
                area.split(":", 1)[-1].strip(),
                ".".join([_code(r[at["MEASURE"]]), *(_code(r[i]) for i in more)]),
                r[at["TIME_PERIOD"]],
                value,
            )
        )
    return out


def ask(start_year: int, url: str) -> dict[str, list[Observation]]:
    with client(headers={"Accept": ACCEPT}) as http:
        return {name: observations(http, url, name, start_year) for name in QUESTIONS}


__all__ = ["QUESTIONS", "Observation", "SourceError", "ask", "client", "observations"]
