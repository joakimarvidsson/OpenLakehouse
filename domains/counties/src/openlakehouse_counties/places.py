"""Numbers of states, and counties that the BEA only gives together."""

from __future__ import annotations

from openlakehouse.pipelines.us_states import STATES

# The Census Bureau's number of each state (FIPS), the first two digits of the number of a county
_NUMBERS = (
    "01AL 02AK 04AZ 05AR 06CA 08CO 09CT 10DE 11DC 12FL 13GA 15HI 16ID 17IL 18IN 19IA 20KS 21KY 22LA 23ME 24MD 25MA "
    "26MI 27MN 28MS 29MO 30MT 31NE 32NV 33NH 34NJ 35NM 36NY 37NC 38ND 39OH 40OK 41OR 42PA 44RI 45SC 46SD 47TN 48TX "
    "49UT 50VT 51VA 53WA 54WV 55WI 56WY"
)
STATE_OF: dict[str, str] = {n[:2]: n[2:] for n in _NUMBERS.split()}
assert set(STATE_OF.values()) == set(STATES)

# Small cities of Virginia belong to no county, and the BEA gives them together with the county around them. The same
# for the 80 people of Kalawao in Hawaii. The first is the largest, whose house prices stand for all.
PARTS: dict[str, tuple[str, ...]] = {
    "15901": ("15009", "15005"),
    "51901": ("51003", "51540"),
    "51903": ("51005", "51580"),
    "51907": ("51015", "51790", "51820"),
    "51911": ("51680", "51031"),
    "51913": ("51035", "51640"),
    "51918": ("51730", "51053", "51570"),
    "51919": ("51059", "51600", "51610"),
    "51921": ("51069", "51840"),
    "51923": ("51081", "51595"),
    "51929": ("51089", "51690"),
    "51931": ("51095", "51830"),
    "51933": ("51121", "51750"),
    "51939": ("51143", "51590"),
    "51941": ("51149", "51670"),
    "51942": ("51153", "51683", "51685"),
    "51944": ("51161", "51775"),
    "51945": ("51163", "51678", "51530"),
    "51947": ("51165", "51660"),
    "51949": ("51175", "51620"),
    "51951": ("51177", "51630"),
    "51953": ("51191", "51520"),
    "51955": ("51195", "51720"),
    "51958": ("51199", "51735"),
}
COMBINED_OF: dict[str, str] = {part: whole for whole, parts in PARTS.items() for part in parts}
