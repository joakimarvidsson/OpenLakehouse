# 0188. A profile of every US county across domains

- Status: Accepted
- Date: 2026-12-27

## Context
Eight pipelines have figures of US counties: people and incomes, moves, air, road deaths, storms, Medicare and health. A question such as "where are incomes high and roads safe" or "which counties are like Travis, Texas" needs
all of them, each with its own newest year, its own way to count and its own list of counties. A person or a small model gets such a join wrong easily.

## Decision
- A new plugin `domains/places`, pipeline `county_profiles`. It loads nothing itself and builds Gold from the Gold tables of the others.
- **One row for each county** in `fct_county_profile`, a column for each figure. `fct_county_figure` has the same by row, with year, rank, percentile and the value of five years before. `dim_figure` says what a figure is,
  where it comes from, its year and its median. `dim_county` has the name and the place.
- **A county is an area of the Bureau of Economic Analysis**: small counties of Virginia and Hawaii whose income is told together are one. Sums of the others are added up over them.
- **The newest year is one that most counties have.** A year with a few counties is not taken.
- **Rare events are for each person and over years**: road deaths over 5 years, storm damage over 10. A county that the source knows and that has no row had none: zero. One that the source does not know is empty.
- **Similar counties** are those with the nearest percentiles in all figures that both have, at least 6. Percentiles, because one county with an extreme value would else decide the distance.
- **Every table has the name of the county**, not only its code, so that a small model does not have to find the join.
- **`better`** says high or low only for figures where most people would agree. The score on the dashboard is the mean of these percentiles. It is a way to sort, not a judgement of a place.
- **A pipeline that has not run is left out**, named in the message, and there after its first run. Only the list of counties is needed.

## Checked
On 2026-12-27, on the full tables: 3,115 counties with 13 figures in 3 seconds. The county most like San Francisco is San Mateo, then Fairfax in Virginia, Santa Clara, and Washington County in Oregon. Every figure was
compared in tests with its source table.

## What it cannot say
- Connecticut has regions in place of counties since 2022. Road deaths and storms still count by the old counties, so these figures are empty there.
- House prices and air are not known in every county: 2,647 and 912 have them.
- Storm damage is an estimate of local offices.

## Alternatives
- A view that joins the tables: the assistant would still have to know years and areas, and ranks would be worked out at each question.
- An embedding of each county: cannot say why two counties are alike.

## Consequences
- A new domain with counties adds a figure with a title, a unit and a query in `figures.py`.
- **Rollback:** go back to the version before. The schema `gld_places` can be deleted.
