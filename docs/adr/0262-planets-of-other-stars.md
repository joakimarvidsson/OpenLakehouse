# 0262. Planets around other stars

- Status: Accepted
- Date: 2027-01-02
- Builds on: ADR-0241 (the `space` domain: launches and objects in orbit), ADR-0259 (a second pipeline in a domain package)

## Context
The `space` domain holds what people sent into orbit. It says nothing about what is out there. The NASA Exoplanet Archive keeps the list of every confirmed planet around another star, 6,488 on 2 January 2027, with its star, how and when it was found, its size, its orbit and its distance from us. It answers questions over the table service of astronomy (TAP) without a key or an account.

## Decision
1. **A pipeline of its own in the `space` package**, `exoplanets_medallion`, with its own source and schedule (Wednesdays 05:25 UTC). A failure of one must not stop the other.
2. **One question to the archive gets every planet**: 23 columns of its table of composite planet data (`pscomppars`), which has one row for each planet with the best known value of each number (setting `exoplanets_url`). The table with one row for each study is not loaded: nobody asks the lakehouse which study to believe.
3. **Every run replaces the list.** The archive corrects values and withdraws planets. An answer with fewer than 95% of the planets that are here, with a planet twice, without a name, star, method or finder, or with a year of discovery before 1988 or after this year, is refused and Gold keeps the last good load.
4. **Gold has three tables**: `gld_space.fct_exoplanet` (each planet), `fct_exoplanets_year` (discoveries by year with the three groups of methods and the running total) and `fct_exoplanet_finder` (telescopes and observatories with their share and rank). No dimension: a planet has one star and one finder, and both are names.
5. **Two things are worked out**, because small models cannot do it reliably: `size_class` by radius (below 1.25, 2, 6 and 15 Earth radii) and `is_temperate`, true when the planet gets between 0.32 and 1.78 times the light that Earth gets. That is a wide habitable zone after Kopparapu et al. (2013). The column comment says that it says nothing about air, water or life.
6. **What kind of number the mass is stands beside it** (`mass_is`: measured, at least, estimated), and the comment of the radius says that it is worked out from the mass where it was not measured. Almost half of the masses in the archive (47%) are estimates from the radius.
7. **Names in plain words**: `found_by`, `year_days`, `light_vs_earth`, `distance_light_years` beside the parsecs of the source.

## Source and licence
The archive is operated by the California Institute of Technology under contract with NASA. Its pages state no licence for the table; they ask for an acknowledgment, which every table comment gives. NASA's general notice says that its data carries no restriction unless marked, and that for data which NASA did not make the user should look at the original source: the values here are facts from published studies. The tests hold 78 lines of the archive's answer unchanged, the planets of 33 well-known stars, which is 1.2% of the table. The whole table is not in the repository.

## Consequences
- The newest year is not over, and a planet counts in the year in which it was found, not in which it was confirmed.
- Numbers of a planet can change between runs, and planets can go.
- `is_temperate` is empty for the 9% of planets without a value for their light.
- **Rollback:** remove the pipeline and drop `brz_space.exoplanets_raw` and the three Gold tables. Nothing else reads them.

## Alternatives considered
- Other catalogues of planets, such as the Extrasolar Planets Encyclopaedia: not examined. The archive of NASA is the one that the telescopes of NASA report to.
- The table with every study of every planet (`ps`, 39,000 rows): several rows for a planet, which a question such as "how many planets" would count several times.
- A dimension of stars: 4,877 stars with five numbers each, which stand on each planet already.
