# 0192. Maps of the counties of the USA

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0142 (maps of states), ADR-0145 (maps of points), ADR-0188 (county profiles), ADR-0189 (health)

## Context
Eight pipelines have figures for each county. Dashboards showed the 400 largest as circles, which lay on top of each other in the East and left most of the country out. ADR-0142 turned maps of counties down because 3,000 shapes
seemed too many. Drawn with the real data, half a page is enough to see the Mississippi Delta, the border with Mexico and the reservations at once.

## Decision
- `places` of a map can be `us_counties`. A county is found by its code of five digits, also when a number has lost its first zero. Names are not used: 31 states have a Washington County.
- **The shapes come with the web app**, from the package `us-atlas`, which is there already: 261 kB compressed, loaded only for such a map.
- **Connecticut and Alaska have two kinds of counties.** Connecticut counts by nine regions since 2022, and a part of Alaska was divided in 2019. Sources change in different years: the CDC has the regions in one table and the
  counties in another. The map shows the kind that the rows have. `us-atlas` lacks the new ones, so `scripts/county_shapes.py` draws them from the Census Bureau's files in the public domain.
- **Counties that are counted together get the same colour.** The Bureau of Economic Analysis adds most cities of Virginia to the county around them, 24 areas in all.
- **A few extremes do not take all colours.** Among more than 200 places, the 2% at each end share the last colour, and the legend says `≥` and `≤`. This holds for all maps with so many places.
- In a widget that the assistant drafts, a column `county_code` makes a map of counties.
- The dashboards of county profiles and health use it.

## Checked
The new regions of Connecticut lie within half a pixel of the edges of the old counties. On the real data, Kentucky and Pennsylvania stay gray for
poor health, because the CDC has no figures of 2023 for them (ADR-0189).

## Alternatives
- A server for map tiles: another service to run, for shapes that change once in years.
- Only a table: nobody sees neighbours in 3,000 rows.

## Consequences
- Territories such as Puerto Rico are not on the map. The note under it says how many rows have no place.
- **Rollback:** an earlier version refuses a dashboard with this kind of map. Change such widgets to a map of points, or delete them, before you go back.
