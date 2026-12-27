# 0210. Businesses, jobs and wages by county and industry

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0011 (contracts), ADR-0134 (joins), ADR-0162 (US counties)

## Context
The platform knew what people of a county earn and how large its economy is, but not what they do. "What is Clark, Nevada known for", "how many breweries are there" and "where did jobs grow" had no answer. The Census Bureau counts all
businesses with employees each year, by industry and county, and gives the files away. The Bureau of Labor Statistics has newer numbers, but binds users to terms.

## Decision
- A plugin `domains/businesses` loads the County Business Patterns since 2012, when today's numbering of industries began.
- **One table for each level.** The files mix totals, sectors, groups and industries in one column, so a sum over all rows counts everybody six times. Gold has a table for totals, one for 20 sectors and one for the finest level that is
  still told: groups of four digits for counties, industries of six digits for states and the country. Any sum in a table is right.
- **What a place is known for** is `times_usa_share`: the share of an industry in the jobs of a place, divided by its share in the country.
- A number that the Bureau keeps secret is empty and not zero, as the files have it.
- The county profiles (ADR-0188) get two more figures: the pay of a job, and the change of jobs in five years.
- The run stops when counties or states do not add up to the country, or an industry has no name.

## Consequences
- On 2026-12-27: 3,156 counties, 12 years, 3.7 million rows for counties, in 80 seconds. 139,831,742 employees in 2023, as the Bureau says. The first counties by what they are known for are Whitfield, Georgia (carpets), Pontotoc,
  Mississippi (furniture), Storey, Nevada (vehicles) and Jackson, Mississippi (ships).
- The newest year is 2023. The Bureau tells a year 18 months after its end.
- Since 2017 an industry with one or two businesses in a county is not in the files, so the groups of a county do not add up to all of its businesses.
- Self-employed people, farm workers, railroads and most of the government are not counted. The comments say so.
- Connecticut has regions in place of counties since 2022.
