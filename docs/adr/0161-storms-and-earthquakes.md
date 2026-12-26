# 0161. Storms and their damage in the USA, and earthquakes worldwide

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (weather of US cities), ADR-0013 (pipeline plugins)

## Context
The lakehouse had the weather of 52 cities, but nothing about what weather does to people and property, and no data by US county. NOAA publishes every storm that its offices know of, with the county,
deaths and an estimate of the damage. The US Geological Survey publishes earthquakes minutes after they happen. Both are in the public domain and need no key.

## Decision
- A new plugin `domains/hazards` loads NOAA's Storm Events Database since 1996, one file a year, and the earthquakes of magnitude 4.5 and more. Before 1996, NOAA has only tornadoes, wind and hail, so
  a comparison over time would mislead. Below 4.5, the catalogue misses many earthquakes outside the USA.
- **Location dimension.** `dim_place` has counties with the number that all US agencies use (FIPS), states, territories, sea areas, countries and `OCEAN`. States join `gld_us_banks.dim_state`, countries
  join `gld_countries.dim_country`. An earthquake belongs to the country at the end of its name, such as "190 km SSE of Baubau, Indonesia". Without one it belongs to the ocean.
- **Counties only where they are known.** Floods and tornadoes are reported by county, heat and snow by forecast zone. Zones are not counties, so those storms belong to their state. So do storms in
  Alaska, Hawaii and the territories, where the numbers of counties are often those of zones.
- **Zero dollars is no estimate.** Offices enter zero both when nothing was damaged and when nobody knows. The fires in Los Angeles in January 2025 have zero. So zero is empty, and the table says that
  damage is missing for some disasters.
- **Only what is new.** NOAA gives a corrected year a new file name, so only those years are fetched and calculated again.
- **Twelve months.** Storms have seasons, so `fct_twelve_months` has the sums of twelve months, which the home page follows (ADR-0160). A sum is empty until all twelve months are there.
- `fct_severe_storm` has only storms that killed somebody or cost at least one million dollars. All others are in `fct_storm_month`, by county, month and kind.

## Alternatives
- FEMA's disaster declarations have the aid that was paid. Its terms count every request as consent, which is for a person to give. Left out.
- NOAA's list of disasters that cost more than a billion dollars has better estimates, but it ended in 2025.

## Consequences
- NOAA publishes storms about three months later. The newest months have earthquakes only.
- Damage is in dollars of its time, not adjusted for inflation.
- The first load is 340 MB. `start_year` makes it smaller.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_hazards`, `slv_hazards` and `gld_hazards`. Nothing else reads them.
