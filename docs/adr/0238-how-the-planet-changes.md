# 0238. How the planet changes

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0194 (weather and climate of US counties), ADR-0157 (emissions by country)

## Context
The platform knows who emits CO2 and how the climate of each US county was. It could not say how warm the whole planet is, how much CO2 is in the air, or what happens to ice and oceans, which people ask first. The agencies that measure this publish small files each month, without a key.

## Decision
- `domains/planet` reads four sources: temperatures since 1850 (NOAAGlobalTemp), CO2, methane and nitrous oxide (NOAA Global Monitoring Laboratory), sea ice (National Snow and Ice Data Center) and sea level (NOAA Laboratory for Satellite Altimetry).
- **The zero is 1850 to 1900**, as in the reports of the UN climate panel and the Paris Agreement, and not that of the source (1991 to 2020), which stands beside it. Each month is compared with the same months, so that seasons do not matter.
- **`dim_zone` is the location dimension**: the planet, its halves, six belts of latitude and the station on Mauna Loa, with their latitudes.
- **One row for each year** in `fct_year` holds everything about the whole planet. Ice is that of the lowest month. A mean of a year needs all its months, and a year that is not over has no rank.
- All files are read each time, because the agencies correct the newest months. If no line is new, nothing changes.

## Checked
On 2026-12-28: 28,262 readings of 20 series in 7 seconds. 2024 was the warmest year (1.43 °C), before 2023 (1.34) and 2025 (1.29). The last ten whole years were 1.18 °C warmer, the Arctic 3.01. CO2 was 427.35 ppm in 2025. The halves of the planet fit to the whole in each of the 2,123 months.

## What it cannot say
- Other institutes find 0.1 °C more or less for the same year, because they fill the gaps of the 19th century in other ways. NOAA is one of about six.
- The sea level ends in February 2025, because the source has published nothing since.
- 1.5 °C in the Paris Agreement is a mean of about 20 years, not that of one.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_planet`, `slv_planet` and `gld_planet` can be deleted. Nothing else reads them.

## Alternatives considered
- NASA's GISTEMP: as good, but its server closed the connection in half of the tries.
- Copernicus: hourly fields and an account for each user.
