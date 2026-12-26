"""What electricity is made from, and the two totals of Ember that tell whether everything is there."""

from __future__ import annotations

from typing import NamedTuple


class Source(NamedTuple):
    source_key: str
    source_name: str  # as Ember writes it
    source_group: str
    sort_order: int

    @property
    def is_clean(self) -> bool:
        return self.source_group != "Fossil"


SOURCES = tuple(
    Source(name.lower().replace(" ", "_"), name, group, i)
    for i, (name, group) in enumerate(
        (
            ("Solar", "Renewable"),
            ("Wind", "Renewable"),
            ("Hydro", "Renewable"),
            ("Bioenergy", "Renewable"),
            ("Other renewables", "Renewable"),
            ("Nuclear", "Nuclear"),
            ("Gas", "Fossil"),
            ("Coal", "Fossil"),
            ("Other fossil", "Fossil"),
        ),
        1,
    )
)
TOTAL, DEMAND, IMPORTS = "total_generation", "demand", "net_imports"
# Sums of the sources above. They are calculated here again.
SUMS = ("Clean", "Fossil", "Renewables", "Wind and solar", "Hydro, bioenergy and other renewables")

# Groups have no ISO code. Where the World Bank has the same group, it gets the World Bank's code, so that it joins to
# gld_countries.dim_country. The others get their name in capital letters, such as G20.
GROUP_CODES = {"World": "WLD", "EU": "EUU", "OECD": "OED"}
