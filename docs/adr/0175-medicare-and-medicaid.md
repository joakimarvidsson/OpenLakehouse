# 0175. What Medicare and Medicaid spend on drugs and care

- Status: Accepted
- Date: 2026-12-27

## Context
The platform had nothing on health, one of the largest parts of the US budget. The Centers for Medicare & Medicaid Services (CMS) publish what they pay for each drug and for the care of people in each county, as
works of the US government, without a key.

## Decision
- A new plugin `domains/medicare`, `medicare_medallion`, loads five datasets: the drugs of Medicare Part D, of Part B and of Medicaid for five years, the newest quarters of Part D, and the payments for care by
  country, state and county since 2014. The catalogue of the site names the files.
- **One drug, one row in `dim_drug`** for all programs, by its name and generic name. The programs write names in capitals of their own and mark mixed rows with a star. Both are taken out of the name, and the
  star becomes `is_mixed`.
- **The parts have to add up.** The makers of a drug add up to the drug, the states and the kinds of care to the country. They do, almost to the dollar. If an edition does not, the run stops.
- **Editions are kept.** Each new one drops its oldest year. Silver takes every year from the newest edition that has it, so the history grows.
- **The newest quarters are a table of their own** (`fct_drug_recent`), because a part of a year must not stand beside whole years, and because the source changes some generic names between the two.
- **Share of private plans** is that of the source: of the people with both parts of Medicare, not of all people.
- **Not kept:** the text on what a drug is used for, and codes and descriptions of procedures. Others may have rights in them.

## Alternatives
- Open Payments (what makers pay to doctors) names single doctors. Not needed here.
- Data of the FDA on drugs (openFDA): asks to accept terms. A person has to decide that.
- Files with each prescriber (25 million rows): names single persons, and the totals by drug are the same.

## Consequences
- Spending is before rebates, which the source may not publish. For many brands they are large, so a drug can cost Medicare much less than the table says. Comments of the tables say it.
- People cannot be added up over drugs, and are missing for Medicaid.
- Payments for care are those of Original Medicare. More than half of the people are in private plans, and CMS does not publish what their care costs.
- **Rollback:** go back to the version before. The schemas `brz_medicare`, `slv_medicare` and `gld_medicare` can be deleted.
