"""What the source calls things, and what they are called here."""

from __future__ import annotations

from typing import NamedTuple


class Measure(NamedTuple):
    column: str
    source: str
    about: str


PEOPLE = (
    Measure("people_in_cars", "Personal Vehicle Passengers", "People in cars, with the driver"),
    Measure("pedestrians", "Pedestrians", "People on foot"),
    Measure("people_in_buses", "Bus Passengers", "People in buses, with the driver"),
    Measure("people_in_trains", "Train Passengers", "People in trains, with the crew"),
)
VEHICLES = (
    Measure("cars", "Personal Vehicles", "Cars and other personal vehicles"),
    Measure("trucks", "Trucks", "Trucks"),
    Measure("buses", "Buses", "Buses"),
    Measure("trains", "Trains", "Trains"),
)
MEASURES = (*PEOPLE, *VEHICLES)

# Border at the source: code and name of the country on the other side
BORDERS = {"US-Mexico Border": ("MEX", "Mexico"), "US-Canada Border": ("CAN", "Canada")}

STATES = {
    "Alaska": "AK",
    "Arizona": "AZ",
    "California": "CA",
    "Idaho": "ID",
    "Maine": "ME",
    "Michigan": "MI",
    "Minnesota": "MN",
    "Montana": "MT",
    "New Mexico": "NM",
    "New York": "NY",
    "North Dakota": "ND",
    "Texas": "TX",
    "Vermont": "VT",
    "Washington": "WA",
}
# The source has no state for this port. "Mt Poe" in its name is Montana, port of entry.
STATE_OF_PORT = {"3315": "Montana"}
