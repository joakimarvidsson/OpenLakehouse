"""The source numbers states in its own way, and has no names of counties."""

from __future__ import annotations

from pathlib import Path

from openlakehouse.pipelines.us_states import STATES

# In the order of the source, which begins with 1, each with the number of the Census Bureau (FIPS)
_ORDER = (
    "AL01 AZ04 AR05 CA06 CO08 CT09 DE10 FL12 GA13 ID16 IL17 IN18 IA19 KS20 KY21 LA22 ME23 MD24 MA25 MI26 MN27 MS28 "
    "MO29 MT30 NE31 NV32 NH33 NJ34 NM35 NY36 NC37 ND38 OH39 OK40 OR41 PA42 RI44 SC45 SD46 TN47 TX48 UT49 VT50 VA51 "
    "WA53 WV54 WI55 WY56 HI15 AK02"
).split()
USA = "US"
ALL_48 = "110"  # the source's number of the 48 states between Canada and Mexico together

# Number of the state in the source: ours
STATE_OF: dict[str, str] = {f"{n:03}": s[:2] for n, s in enumerate(_ORDER, 1)} | {ALL_48: USA}
_FIPS = {f"{n:02}": s[2:] for n, s in enumerate(_ORDER, 1)}
_STATE = {s[2:]: s[:2] for s in _ORDER} | {"11": "DC"}
# The source counts the capital as a county of Maryland.
_MOVED = {"18511": "11001"}


def counties() -> list[dict[str, str]]:
    """Each county with its number in the source, its number of the Census Bureau, its name and its state."""
    lines = (Path(__file__).parent / "counties.txt").read_text(encoding="utf-8").splitlines()
    names = dict(line.split(" ", 1) for line in lines if not line.startswith("#"))
    theirs = {fips: number for number, fips in _FIPS.items()}
    moved = {ours: place for place, ours in _MOVED.items()}
    out = []
    for code, name in names.items():
        state = _STATE[code[:2]]
        full = name if state == "DC" else f"{name}, {STATES[state][0]}"
        out.append(
            {
                "place": moved.get(code) or theirs[code[:2]] + code[2:],
                "county_code": code,
                "county": full,
                "state_code": state,
            }
        )
    return out
