"""Shapes of the counties that the package us-atlas does not have yet, for maps of counties (ADR-0192).

Connecticut counts by nine planning regions since 2022, and a part of Alaska was divided in 2019. Their borders come
from the cartographic boundary files of the US Census Bureau (public domain), drawn flat in the same way as us-atlas
draws the others. Only needed again when counties change:

    curl -o counties.zip https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_county_5m.zip
    python3 -I scripts/county_shapes.py counties.zip apps/web/src/lib/newCounties.json
"""

from __future__ import annotations

import json
import struct
import sys
import zipfile
from math import cos, radians, sin, sqrt
from pathlib import Path

NEW = {"09110", "09120", "09130", "09140", "09150", "09160", "09170", "09180", "09190", "02063", "02066"}
Point = tuple[float, float]


def names(dbf: bytes) -> list[dict[str, str]]:
    """The rows of a dBASE table."""
    count, start, width = struct.unpack("<IHH", dbf[4:12])
    fields, at = [], 1
    for i in range(32, start - 1, 32):
        name, size = dbf[i : i + 11].split(b"\0")[0].decode(), dbf[i + 16]
        fields.append((name, at, at + size))
        at += size
    rows = (dbf[start + n * width : start + (n + 1) * width] for n in range(count))
    return [{name: row[a:b].decode("utf-8").strip() for name, a, b in fields} for row in rows]


def rings(shp: bytes) -> list[list[list[Point]]]:
    """The borders of each polygon of a shapefile, in degrees east and north."""
    out, at = [], 100
    while at < len(shp):
        size = 2 * struct.unpack(">I", shp[at + 4 : at + 8])[0]
        body = shp[at + 8 : at + 8 + size]
        parts, points = struct.unpack("<II", body[36:44])
        starts = [*struct.unpack(f"<{parts}I", body[44 : 44 + 4 * parts]), points]
        flat = struct.unpack(f"<{2 * points}d", body[44 + 4 * parts : 44 + 4 * parts + 16 * points])
        xy = list(zip(flat[::2], flat[1::2], strict=True))
        out.append([xy[a:b] for a, b in zip(starts, starts[1:], strict=False)])
        at += 8 + size
    return out


def flat(east: float, north: float, alaska: bool) -> Point:
    """The equal area projection of Albers, as d3.geoAlbersUsa with 1,300 pixels for a radian draws it on 975 by 610."""
    if alaska:
        turn, (east0, north0), (south_line, north_line) = 154, (-2, 58.5), (55, 65)
        scale, x0, y0 = 1300 * 0.35, 487.5 - 0.307 * 1300, 305 + 0.201 * 1300
    else:
        turn, (east0, north0), (south_line, north_line) = 96, (-0.6, 38.7), (29.5, 45.5)
        scale, x0, y0 = 1300, 487.5, 305
    n = (sin(radians(south_line)) + sin(radians(north_line))) / 2
    c = 1 + sin(radians(south_line)) * (2 * n - sin(radians(south_line)))

    def raw(x: float, y: float) -> Point:
        r = sqrt(c - 2 * n * sin(radians(y))) / n
        return r * sin(n * radians(x)), sqrt(c) / n - r * cos(n * radians(x))

    x, y = raw((east + turn + 180) % 360 - 180, north)
    x1, y1 = raw(east0, north0)
    return round(x0 + scale * (x - x1), 2), round(y0 - scale * (y - y1), 2)


def main(archive: str, target: str) -> None:
    with zipfile.ZipFile(archive) as z:
        files = {Path(n).suffix: z.read(n) for n in z.namelist() if Path(n).suffix in (".shp", ".dbf")}
    out = []
    for row, borders in zip(names(files[".dbf"]), rings(files[".shp"]), strict=True):
        if row["GEOID"] in NEW:
            drawn = [[flat(x, y, row["STATEFP"] == "02") for x, y in ring] for ring in borders]
            lean = [[p for i, p in enumerate(r) if i == 0 or p != r[i - 1]] for r in drawn]
            out.append({"id": row["GEOID"], "name": row["NAME"], "rings": [r for r in lean if len(r) > 3]})
    if lost := NEW - {s["id"] for s in out}:
        raise SystemExit(f"{archive} lacks {', '.join(sorted(lost))}")
    out.sort(key=lambda s: s["id"])
    Path(target).write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
