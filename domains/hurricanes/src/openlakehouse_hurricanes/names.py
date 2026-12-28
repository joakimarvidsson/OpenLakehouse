"""What the codes of the National Hurricane Center mean, and the scale of strength."""

from __future__ import annotations

BASINS = (
    ("AL", "Atlantic", "The North Atlantic with the Caribbean Sea and the Gulf of Mexico. Records since 1851"),
    ("EP", "Eastern Pacific", "West of Mexico and Central America, to 140 degrees west. Records since 1949"),
    ("CP", "Central Pacific", "Around Hawaii, from 140 degrees west to the date line. Storms that formed there"),
)
STATUS = {
    "HU": "Hurricane",
    "TS": "Tropical storm",
    "TD": "Tropical depression",
    "SS": "Subtropical storm",
    "SD": "Subtropical depression",
    "EX": "Extratropical storm",
    "ET": "Extratropical storm",
    "LO": "Remnant low",
    "WV": "Tropical wave",
    "DB": "Disturbance",
}
STORM = ("HU", "TS", "SS")  # counts as a storm that gets a name
CYCLONE = (*STORM, "TD", "SD")
# Saffir-Simpson: least wind in knots (sustained, one minute), from the strongest
CATEGORIES = ((137, 5), (113, 4), (96, 3), (83, 2), (64, 1))
MPH, KMH = 1.15078, 1.852
NORMAL = (1991, 2020)  # the 30 years that NOAA calls normal
