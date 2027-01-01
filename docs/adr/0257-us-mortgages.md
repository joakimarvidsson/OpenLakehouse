# 0257. US mortgages

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0011 (data contracts)

## Context
There are house prices and rents here, and nothing about who gets the money to buy. US lenders have to report every application for a mortgage under the Home Mortgage Disclosure Act (HMDA). The files have 12 to 26 million rows and 100 columns for each year, several GB each. The service behind the HMDA Data Browser counts them on request.

## Decision
- `domains/mortgages` asks the service for counts and sums, and stores 160,000 numbers in place of 122 million rows: `mortgages_medallion`.
- **Six ways to divide each year:** purpose, kind of loan, kind of home, race, ethnicity, sex. The service answers for one of them and the decision of the lender at a time. All six must have the same total in every state and year, or the run stops. A new kind that we do not know shows itself that way.
- **How often lenders say no** is the part of the *decided* applications: made, approved but not taken, and denied. Withdrawn and incomplete ones say nothing about the lender, and loans bought from another lender would count twice.
- **Amounts only for loans that were made.** Amounts of denied applications have typing errors that move the sum of a whole state.
- **Only a year that changed is read again.** Lenders correct their reports for three years. One question for each year compares the country with Bronze.
- **100 lenders a year** have about two thirds of the records. All 6,568 are in `dim_lender`.
- States join `gld_us_banks.dim_state`, the location dimension that the other US datasets use.

## Checked
On 2026-12-28 against the service, all of 2018 to 2025 in 250 seconds: 6.83 million mortgages in 2025, 3.59 million of them to buy a home (2021: 5.41 million). Refused: 22.6% in all, 13.9% of those who want to buy. Rocket Mortgage made 6.3% of all mortgages, United Wholesale Mortgage 6.2%.

## What it cannot say
- **Why groups differ.** Lenders refuse Black applicants more often than white ones (35.5% and 20.2% in 2025). The counts do not know income, debts, credit score or the home, so this does not show how much of it is unequal treatment. The comments of the tables and the dashboard say so.
- Means include whole buildings, and one large one counts like many homes. The service gives no medians.
- Race, ethnicity and sex are not given for 9 to 17% of the mortgages.
- Years before 2018 have other columns and are not in the service. The newest year comes in spring.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_mortgages`, `slv_mortgages` and `gld_mortgages` can be deleted. Nothing else reads them.

## Alternatives considered
- Loading the files: about 40 GB for eight years, for the same figures. It would allow medians and income, and can come later as its own pipeline.
- Counties and metro areas: 3,000 places for each question. A later step.
- Age of the applicants: the service needs 14 seconds for each answer.
