# 0127. The US national debt by day and by kind of security

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0123 (US interest rates), ADR-0013 (pipeline plugins)

## Context
The interest rates say what a new US government bond pays. What the government owes, in which kinds of securities, and what it pays for them on average is the other half.
The US Treasury publishes it as [Fiscal Data](https://fiscaldata.treasury.gov/api-documentation/), without a key.

## Decision
- **Three tables become one star.** `gld_debt.fct_debt_day` has the debt of each working day since April 1993. `gld_debt.fct_security_month` has it by kind of security at
  the end of each month since 2001, next to the average interest on it, and joins to `gld_debt.dim_security`.
- **Two names of one security become one key.** The table of amounts says "Bills" and the one of interest "Treasury Bills". A new kind of security needs no release.
- **The two sources of amounts check each other.** Where a month ends on a working day, the securities have to add up to the debt of that day, to a thousandth. If not, the
  run stops and Gold stays as it was. In 25 years, no month is off.
- **Lines with totals are left out**, so that nobody counts them twice.
- **The interest of a year is an estimate**: the amount times the average rate of the month. The table says so.
- **Later runs load the last two years**, because the Treasury corrects figures. `from_year` asks for more.

## Alternatives
- The interest that was really paid, by month: another table of the Treasury, with other names of securities. A possible next step.
- The debt of all countries: `gld_countries.fct_country_year` has the debt of central governments as a share of the economy (ADR-0125).

## Consequences
- The pipeline needs access to `api.fiscaldata.treasury.gov`. `OLH_DEBT_URL` names a mirror.
- Before September 1997 only the whole debt is known by day, not who holds it.
- **Rollback:** delete the schemas `brz_debt`, `slv_debt` and `gld_debt`. Nothing else reads them.
