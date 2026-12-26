# 0153. What the US government buys, from USAspending.gov

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0013 (pipeline plugins), ADR-0150 (the US budget)

## Context
The US government signed contracts for 779 billion dollars in the fiscal year 2025. Which companies, industries and states live from it is asked often, and
fits what we have on companies, states and the budget. USAspending.gov answers without a key. Single contracts are millions of rows for each year; sums answer nearly every question.

## Decision
- A new plugin `domains/contracts` asks for sums of each fiscal year: by month, agency, state, country, industry (the 200 largest, about 97% of the money) and company (the 300 largest
  registrations). About six questions a year and page, one after the other.
- Gold is a star schema with four dimensions. `dim_place` is the location dimension: states, territories and countries where the work is done. It joins to `gld_countries.dim_country` and
  `gld_us_banks.dim_state`.
- The site gives the same money in several ways, so the pipeline compares them: agencies, and states with countries, have to add up to the months. Otherwise the run stops and Gold stays
  as it was.
- A year is complete 90 days after its end, because the armed forces publish that late. Changes to the year before are empty until then.
- **No numbers of Dun & Bradstreet.** The site still delivers them, but they are not ours to store. Companies are loaded since the fiscal year 2023 only, with the government's own number.
- A large company has many registrations. `dim_company.company` is its name without Inc. or Corp., to add them up. Subsidiaries with another name stay apart: Sikorsky is not counted with
  Lockheed Martin.

## Alternatives
- The archive of all contracts: some gigabytes for each year. Too much for a laptop, for the same answers.
- Grants and loans: paid mostly to states for health care, another question. They can follow with the same plugin.

## Consequences
- The pipeline needs access to `api.usaspending.gov` and takes about eight minutes for ten years. The weekly refresh asks for the newest three, because later changes are mostly there.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_contracts`, `slv_contracts` and `gld_contracts`. Nothing else reads them.
