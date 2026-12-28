# 0241. Rocket launches and objects in orbit

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0125 (countries of the World Bank)

## Context
"How many rockets did SpaceX launch in 2025", "who has the most satellites" and "how much debris is up there" are questions that people ask, and no table could answer them. The best open source is GCAT, the catalogue that the astronomer Jonathan McDowell keeps by hand and changes on most days, under CC BY 4.0. It has places with coordinates, so it is also a good example of a location dimension.

## Decision
- `domains/space` loads five files: launches, sites, organizations, rockets, and all objects.
- **Only launches into orbit and beyond.** The list also has 68,000 missiles and sounding rockets. They are not in Bronze. Rockets that exploded or stopped on the pad before the launch are left out too, as in the counts of the source.
- **`dim_site` is a location dimension** with name, country, latitude and longitude. The catalogue gives a place a new code when its owner changes (Baikonur has two, Vandenberg five). They are one site here. The country is the one where the place is today, so Baikonur is in Kazakhstan, while the launch belongs to the Soviet Union or Russia.
- **Names that people use.** Codes such as J or SU become Japan and Soviet Union, with ISO codes to join other tables. Chang Zheng becomes Long March. The lists are in `places.py`. A country that is not in them gets the name of the catalogue and a warning.
- **A launch succeeds from 75 of 100 points on**, as the source defines it. Below that and above zero it is a partial failure.
- **`fct_orbit_year` counts debris from the breakup**, and not from the launch of the satellite: 2007 stands out for the satellite that China shot at.
- `fct_country` has one row for each country, where questions that compare countries start.

## Checked
On 2026-12-28: 7,472 launches from 44 sites and 84,253 objects, 34,813 of them in orbit and 17,359 satellites that work. 310 launches in 2026 so far: 153 of the United States, 99 of China. Every launch but one has a site: the place of a Chinese test in 2021 is not known.

## What it cannot say
- "Works" is what the author believes. Nobody outside can be sure for military satellites.
- Rocket Lab counts for New Zealand, as in the source, though the company has its seat in the United States.
- Small debris is not in any catalogue: radars see pieces from about 10 cm on in low orbits.
- Mass in orbit and what a rocket can carry are estimates.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_space`, `slv_space` and `gld_space` can be deleted. Nothing else reads them.

## Alternatives considered
- Space-Track of the US Space Force: needs an account, and its terms forbid passing the data on.
- CelesTrak: orbits of today, without launches, sites or history.
- Launch Library 2: 15 questions an hour without a key.
