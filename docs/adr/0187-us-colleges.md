# 0187. Colleges in the USA, their prices, and what graduates earn

- Status: Accepted
- Date: 2026-12-27

## Context
What a degree costs and what it pays is one of the largest money decisions of a household, and explains debt, moves and incomes that are already here. The US Department of Education joins its surveys of colleges with
student loans and tax records in the College Scorecard. The files are a work of the US government and need no key. They are awkward: 3,379 columns with names such as `NPT41_PRIV`, one file for each year, and figures in a
file that are about another year than the file.

## Decision
- A new plugin `domains/colleges`, `colleges_medallion`, loads one archive with 30 school years, a file with the newest figures, and a file of programs. 40 columns of the first and 16 of the second are kept.
- **Two dimensions.** `dim_college` has every college since 1996 with city, state, coordinates (of open ones), owner and degrees, also those that closed. `dim_program` names what can be studied and its field.
- **Four questions, four kinds of table.** `fct_college` compares colleges today, one row for each. `fct_college_year` is their history. `fct_college_program` says what each college teaches and what its graduates owe and
  earn. `fct_usa_program` says what a program pays in the whole country. `fct_state_year` and `fct_usa_year` have means that count each college by its students.
- **A figure is in the school year that it is about.** The surveys of prices after grants, aid and completion ask about the year that is over, so the source has them in the file of the year after. The pipeline moves
  them back. Without this, the newest price after grants of a college would stand next to tuition of a year later.
- **Prices of a year and of a whole program are not mixed.** Career schools tell the price of the whole program. `price_is_for` says which one it is, and the means leave whole programs out.
- **The newest archive is found on the page of the source**, because its name has a date. Only a link to the known host, or one next to the page of a mirror, is followed.
- **A page that refuses the network does not stop the load.** On the day of this decision the page answered 403 to a machine of GitHub. The run then takes the archive that it loaded before, or else the newest one of that day,
  and says in its log that there may be a newer one.
- The run stops if the archive lacks a year, a file or a column, if the newest file has much fewer colleges than the last year, or if a program has two figures for the whole country.
- **Tables of facts have the name of the college and of the subject**, not only their codes. A small model that was asked for the best paid degrees found "bachelor" and stopped.

## Checked
On 2026-12-27, the whole archive: 12,533 colleges, of which 6,196 are open, and 218,014 programs of colleges.
- The year of each group of figures was found by comparing the file of the newest figures, for which the [glossary](https://collegescorecard.ed.gov/data/glossary/) tells the year, with the files of all years. Prices after
  grants are those of 2024 to 2025 and stand in the file of 2025 to 2026, students in autumn 2024 in the file of 2024 to 2025.
- Mean tuition and fees of a public college with bachelor's degrees rose from 3,627 to 11,333 US dollars between 2001 and 2024.
- Bachelor's degrees with 1,000 graduates or more that pay the most after four years: pharmaceutical sciences, computer engineering and computer science. Theatre, dance and studio arts pay the least.

## What it cannot say
- Earnings and debt are those of students with federal aid. Students whose families pay everything are not in it.
- Earnings say what graduates earn, not what the college did for it: those who were admitted differ.
- Money is not adjusted for prices, except where the source did it (earnings of programs, in dollars of 2024 today).
- Colleges are counted by campus. Earnings and debt are for all places of a college together.
- Students of 2000 are missing in the source.

## Alternatives
- The programming interface of the same source: needs a key for each user and is slow for all colleges.
- IPEDS, the surveys behind it: hundreds of files, without debt and earnings.
- Older files of programs: two school years together and mostly without earnings. They can be added later.

## Consequences
- The assistant can answer what a college costs, how it changed, and which degree pays.
- **Rollback:** go back to the version before. The schemas `brz_colleges`, `slv_colleges` and `gld_colleges` can be deleted.
