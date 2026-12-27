# 0166. What the US government gives: grants, with and without Medicaid

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0153 (contracts from USAspending.gov)

## Context
ADR-0153 left the grants for later. They are larger than the contracts: 1,244 billion dollars in the fiscal year 2025 against 779. "Which states live from federal money?" needs both.

## Decision
- A second pipeline in `domains/contracts`, `grants_medallion`, asks the same site for grants: by month, agency, programme (the 500 largest, more than 99% of the money), state, country and, since 2023,
  recipient (the 300 largest).
- **Medicaid apart.** The health insurance for people with low incomes is more than half of all grants, so a ranking of the states by grants is a ranking by Medicaid. It is asked for by state, and
  `fct_place_year` has the sum with it, without it, and both for each person.
- **One set of steps.** Contracts and grants share `spending.py`. Each says what it asks for and which tables it builds, so a fix helps both. The tables of the contracts stay as they are.
- **Checks:** agencies, and states with countries, have to add up to the months, and Medicaid by state to what the list of programmes says. Otherwise the run stops, and Gold stays as it was.
- **A year without a large agency is not complete.** On 2026-12-27 the Department of Health, with two thirds of all grants, had published nearly nothing for 2026. After 90 days the year would have counted as
  complete, with 75% less money than the year before. Now a year waits for every agency that had more than 5% of the year before, for contracts too, and the run says which one is missing.
- Grants to people have no name at the source and are set aside. DUNS numbers are never stored, as in ADR-0153.

## Alternatives
- Payments to people, such as pensions, and loans: other questions. The budget (ADR-0150) has their sums.
- Every single grant: millions of rows for the same answers.

## Consequences
- Money for a state is not always spent there: a department of the state passes it on to cities and hospitals.
- The District of Columbia has the seat of many organisations, so its grants for each person say little. The map leaves it out.
- **Rollback:** go back to the version before. The schemas `brz_grants`, `slv_grants` and `gld_grants` can be deleted.
