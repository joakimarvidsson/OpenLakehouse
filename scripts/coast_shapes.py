"""Shapes of the coasts where hurricanes come ashore, to name the place of a landfall (ADR-0248).

The states come from ``us-atlas`` (US Census Bureau) and the countries from ``world-atlas`` (Natural Earth), both in
the public domain and already in ``apps/web``. Only needed again when borders change:

    python3 -I scripts/coast_shapes.py apps/web/node_modules domains/hurricanes/src/openlakehouse_hurricanes/coasts.json
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

Point = tuple[float, float]
Ring = list[Point]
WEST, EAST, SOUTH, NORTH = -180.0, -5.0, 5.0, 60.0  # where storms of the Atlantic and the eastern Pacific come ashore
CODES = {
    "Alabama": "AL",
    "California": "CA",
    "Connecticut": "CT",
    "Delaware": "DE",
    "Florida": "FL",
    "Georgia": "GA",
    "Hawaii": "HI",
    "Louisiana": "LA",
    "Maine": "ME",
    "Maryland": "MD",
    "Massachusetts": "MA",
    "Mississippi": "MS",
    "New Hampshire": "NH",
    "New Jersey": "NJ",
    "New York": "NY",
    "North Carolina": "NC",
    "Oregon": "OR",
    "Rhode Island": "RI",
    "South Carolina": "SC",
    "Texas": "TX",
    "Virginia": "VA",
    "Washington": "WA",
}
# Rims of Africa and Europe where no storm has come ashore as one
NOT = {"AND", "DZA", "ESH", "GMB", "GIN", "GNB", "GRL", "LBR", "MAR", "MLI", "MRT", "SEN", "SLE", "BFA", "CIV", "GHA"}
TERRITORIES = {"Puerto Rico": "PRI", "United States Virgin Islands": "VIR"}
NAMES = {
    "Antigua and Barb.": "Antigua and Barbuda",
    "British Virgin Is.": "British Virgin Islands",
    "Cayman Is.": "Cayman Islands",
    "Dominican Rep.": "Dominican Republic",
    "St. Kitts and Nevis": "Saint Kitts and Nevis",
    "St. Vin. and Gren.": "Saint Vincent and the Grenadines",
    "St-Barthélemy": "Saint Barthelemy",
    "St-Martin": "Saint Martin",
    "St. Pierre and Miquelon": "Saint Pierre and Miquelon",
    "Turks and Caicos Is.": "Turks and Caicos Islands",
    "United States Virgin Islands": "US Virgin Islands",
}


def shapes(file: Path, layer: str) -> Iterator[tuple[str, str, list[Ring]]]:
    """Code, name and outer borders of each area of a TopoJSON file, in degrees east and north."""
    topology = json.loads(file.read_text())
    (sx, sy), (tx, ty) = topology["transform"]["scale"], topology["transform"]["translate"]
    arcs = []
    for steps in topology["arcs"]:
        x = y = 0
        line = []
        for dx, dy in steps:
            x, y = x + dx, y + dy
            line.append((x * sx + tx, y * sy + ty))
        arcs.append(line)
    for area in topology["objects"][layer]["geometries"]:
        parts = [area["arcs"]] if area.get("type") == "Polygon" else area.get("arcs", [])
        rings = []
        for part in parts:
            ring: Ring = []
            for i in part[0]:
                arc = arcs[i] if i >= 0 else arcs[~i][::-1]
                ring += arc[1 if ring else 0 :]
            rings.append(ring)
        yield area.get("id", ""), area["properties"]["name"], rings


def short(ring: Ring) -> list[Point]:
    """Two decimals are a kilometre. The source of the tracks has one."""
    out: list[Point] = []
    for x, y in ring:
        point = (round(x, 2), round(y, 2))
        if not out or point != out[-1]:
            out.append(point)
    return out


def near(ring: Ring) -> bool:
    return any(WEST <= x <= EAST and SOUTH <= y <= NORTH for x, y in ring)


def of_france(ring: Ring) -> str:
    x, y = ring[0]
    if x > -20:
        return "France"
    return "French Guiana" if y < 10 else "Martinique" if y < 15.2 else "Guadeloupe"


def main(modules: Path, target: Path) -> None:
    numbers = {n: three for _, three, n, *_ in json.loads((modules / "i18n-iso-countries/codes.json").read_text())}
    areas: dict[tuple[str, str | None, str], list[Ring]] = {}
    for _, name, rings in shapes(modules / "us-atlas/states-10m.json", "states"):
        if name in CODES or name in TERRITORIES:
            key = (TERRITORIES.get(name, "USA"), CODES.get(name), NAMES.get(name, name))
            areas[key] = rings
    for number, name, rings in shapes(modules / "world-atlas/countries-50m.json", "countries"):
        code = numbers.get(number)
        if code is None or code in {"USA", *TERRITORIES.values(), *NOT}:
            continue
        for ring in rings:
            place = of_france(ring) if code == "FRA" else NAMES.get(name, name)
            areas.setdefault((code, None, place), []).append(ring)
    out = []
    for (country, state, place), rings in sorted(areas.items(), key=lambda a: (a[0][0], a[0][2])):
        kept = [r for ring in rings if near(ring) and len(r := short(ring)) > 3]
        if kept:
            out.append({"country_code": country, "state_code": state, "place": place, "rings": kept})
    target.write_text("[\n" + ",\n".join(json.dumps(a, separators=(",", ":")) for a in out) + "\n]\n")
    print(f"{len(out)} areas, {target.stat().st_size:,} bytes")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
