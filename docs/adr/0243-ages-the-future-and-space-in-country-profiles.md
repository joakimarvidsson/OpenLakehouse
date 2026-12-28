# 0243. Ages, the future and space in the country profiles

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0203 (country profiles), ADR-0240 (population to 2100), ADR-0241 (rockets and satellites)

## Context
The country profiles put what the other pipelines know in one row. Two new sources know things about countries that the profiles lacked: how old the people are and how many there will be, and who has satellites and launches rockets.

## Decision
- **Six figures**: median age, people of 65 or more, migration for each 1,000 inhabitants, people in 2050 compared with now, working satellites, and launches into orbit in the last full year.
- Ages are those of this year. The estimates of the UN end in 2023, so these are its forecast for this year, which changes little for ages. **Migration is the last estimate and no forecast**, because moves depend on wars and laws.
- **A country that the catalogue of space does not name has zero** satellites and launches, and not an unknown number.
- No end is called better. Whether an old or a shrinking population is bad is not for a table to say.
- **Ties are told.** 132 countries have no working satellite. `standing` said "lowest of 217" for each, which reads as something special. It now adds "with 131 equal", in the profiles of counties and states too.

## Checked
On real tables on 2026-12-28: 216 of 217 countries have the figures of the UN (the World Bank's "Channel Islands" are two areas there), all have those of space. Albania: 18.6% fewer people in 2050. Sweden: median age 40.4 years, seven working satellites. The country most like the United States is now Australia, before it was the United Kingdom, because ages and the growth to 2050 count too.

## Consequences
- The columns are added to the tables on the next run. Without the two pipelines the columns are empty, and the run says so.
- **Rollback:** go back to the version before. Its pipeline leaves the new columns empty, and they can stay.
