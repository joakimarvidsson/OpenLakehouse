# 0186. Moves and incomes in the USA, from tax returns

- Status: Accepted
- Date: 2026-12-27

## Context
Where people move and what they earn explains house prices, loans, elections and the need for power, which are already here. The Internal Revenue Service (IRS) counts it for every county and state from about 130 million
pairs of tax returns: a move is a return with another address than the year before. The files are free to copy and need no key. They are awkward to use: codes such as 96, 97 and 98 mix sums with places, -1 stands for a
number that is not told, some rows are there twice, and some years have other names, letters and codes.

## Decision
- A new plugin `domains/moves`, `moves_medallion`, loads five files about moves and one about incomes for each year since 2012. Before 2012 returns were matched in another way, and incomes had other groups.
- **Two places in one row.** `fct_county_move` and `fct_state_move` have the place that people left and the one they came to. Both join the location table `dim_county`, or `dim_state`. Sums and places with few returns are
  not in it.
- **A balance for each place.** `fct_county_year` and `fct_state_year` take the totals of the source, not the sum of the pairs, because pairs with fewer than 20 returns are not told. A figure that is not told is empty.
- **Who moves** is in `fct_state_group_year`: one row for each pair of age and income. The totals of the source are not in it, so that nobody adds them up.
- **What people earn** is in `fct_county_income_year` and `fct_county_income_class`, by the year in which it was earned.
- **The run stops** if those who came to one place from another are not those who left it, if ages and incomes do not add up to the sum of the source, if counties do not add up to their state, or if there is a code
  that is not known.

## Checked
On 2026-12-27, all files: 731,950 moves from county to county, about 33,000 from state to state. In every year the balances of all states add up to less than 50 people. The files of those who came and of those who left differ
in at most 0.3% of the pairs. Florida won 15.8 billion US dollars of income in 2023 to 2024 and 20.6 billion the year before, California lost 14.3 and 11.9 billion.

## What it cannot say
- People without a tax return are not in it: many with low incomes, and many who are old.
- The share of people who moved to another state jumps: 2.4% in 2014, 1.8% in 2015, 2.4% in 2016, 3.3% in 2017, 2.5% in 2018. People did not change that much. [DeWaard and others (2022)](https://link.springer.com/article/10.1007/s11113-021-09663-6)
  warn about the data since 2011, and the [guide of the IRS](https://www.irs.gov/pub/irs-soi/2223inpublicmigdoc.pdf) says that it changed how it handles and matches returns. The tables say: compare places within a year.
- The income is the one of the year before the second return, which can have been earned at the old place.

## Alternatives
- The survey of the Census Bureau (American Community Survey): needs a key and asks a sample. `gld_us_counties` has the Bureau's estimate of the balance of each county.
- The years 1990 to 2011: other files and another method. They can be added later as their own tables.

## Consequences
- On 2026-12-27 the newest moves are those of 2023 to 2024, which came on 19 November 2026, and the newest incomes those of 2023.
- Connecticut has planning regions in place of counties since 2022. `is_current` in `dim_county` says which of them exist.
- **Rollback:** go back to the version before. The schemas `brz_moves`, `slv_moves` and `gld_moves` can be deleted.
