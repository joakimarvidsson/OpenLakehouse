"""Where on land a storm is: the state or country at a point, from ``coasts.json`` (``scripts/coast_shapes.py``)."""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from math import cos, hypot, radians
from typing import NamedTuple

KM = 111.2  # of a degree of latitude
FAR_KM = 80  # Small islands are not in the shapes, and the source rounds to 11 km


class Place(NamedTuple):
    country_code: str
    state_code: str | None
    name: str


class _Shape(NamedTuple):
    place: Place
    ring: list[tuple[float, float]]
    west: float
    east: float
    south: float
    north: float


@cache
def _shapes() -> list[_Shape]:
    out = []
    for area in json.loads(files(__package__).joinpath("coasts.json").read_text()):
        place = Place(area["country_code"], area["state_code"], area["place"])
        for ring in area["rings"]:
            xs, ys = [x for x, _ in ring], [y for _, y in ring]
            out.append(_Shape(place, [(x, y) for x, y in ring], min(xs), max(xs), min(ys), max(ys)))
    return out


def ashore(x: float, y: float) -> Place | None:
    """The place whose land has the point, in degrees east and north."""
    for s in _shapes():
        if not (s.west <= x <= s.east and s.south <= y <= s.north):
            continue
        inside = False
        for (ax, ay), (bx, by) in zip(s.ring, s.ring[1:], strict=False):
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                inside = not inside
        if inside:
            return s.place
    return None


def _apart(x: float, y: float, a: tuple[float, float], b: tuple[float, float], wide: float) -> float:
    """Kilometres from a point to a part of a coast. ``wide``: how long a degree of longitude is there."""
    ax, ay, bx, by = (a[0] - x) * wide, a[1] - y, (b[0] - x) * wide, b[1] - y
    dx, dy = bx - ax, by - ay
    size = dx * dx + dy * dy
    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / size)) if size else 0.0
    return KM * hypot(ax + t * dx, ay + t * dy)


def nearest(x: float, y: float) -> Place | None:
    """The place at the point, or the nearest coast if that is not far."""
    if place := ashore(x, y):
        return place
    wide = cos(radians(y))
    dy, dx = FAR_KM / KM, FAR_KM / KM / wide
    best: tuple[float, Place | None] = (FAR_KM, None)
    for s in _shapes():
        if s.west - dx <= x <= s.east + dx and s.south - dy <= y <= s.north + dy:
            km = min(_apart(x, y, a, b, wide) for a, b in zip(s.ring, s.ring[1:], strict=False))
            if km < best[0]:
                best = (km, s.place)
    return best[1]
