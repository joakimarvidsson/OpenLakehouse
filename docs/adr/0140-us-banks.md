# 0140. Banks of the United States and their failures, from the FDIC

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0013 (pipeline plugins), ADR-0117 (companies and their filings), ADR-0134 (joins)

## Context
The platform had companies that report to the SEC, interest rates and central banks, and no banks: most American banks are not listed anywhere, so they do not file with the SEC.
The Federal Deposit Insurance Corporation (FDIC) has every one of them, with the place of its main office, its figures by quarter and every failure since 1934.

## Decision
- A new plugin, `domains/banks`, asks the FDIC's public interface, without a key. It loads the figures of insured banks by quarter from 2015 on (`from_year`, back to 1984), the
  list of all banks, open and closed, and the list of failures.
- **Gold** has two dimensions. `dim_bank` is a location dimension: city, county, state and coordinates of each bank, with its kind, regulator, owner, and when it opened and
  closed. `dim_state` has the states and territories. `fct_bank_quarter` has size, deposits, loans and profit, and `fct_bank_failure` has each failure, what became of the
  deposits, and what it cost.
- **Hidden losses are a column.** Securities that a bank holds to maturity stand in its books at cost. The report also says what they are worth, so the difference is known. At
  the end of 2022 it was 98% of the equity of Silicon Valley Bank, which failed ten weeks later.
- **A page that is missing is noticed.** The FDIC says how many rows it has, and a run fails when it got another number.
- Banks correct their reports, so the last five quarters are asked for again when the FDIC has a new edition. Older ones are loaded once.
- **Three checks stop a run before Gold changes:** our share of equity has to be the one that the FDIC gives for every row, domestic deposits have to be part of all deposits, and
  every quarter and failure has to have its bank and state.
- A few banks report and are not in the list of banks (6 since 2015). They are in the dimension with the name and place of their last report.
- The weekly test against the FDIC also compares our totals of a year with those that the FDIC adds up itself.

## Licence
Works of the United States government are in the public domain, and the [catalogue of its data](https://catalog.data.gov/dataset/fdic-bankfind-suite-api) says so for this
interface. The table comments name the FDIC. Rows of 82 banks and 599 failures are in the repository for tests, unchanged.

## Alternatives
- The reports of banks in bulk from the FFIEC: more detail, but thousands of columns and no list of failures.
- Only the figures of the SEC: they leave out most banks.

## Consequences
- The first run asks about 60 questions and takes about two minutes. Later ones take seconds.
- Only banks with more than a billion dollars say how much of their deposits is not insured. For others it is empty. It is an estimate of the bank, and can be more than 100% of
  the domestic deposits.
- Banks that are open but not insured are in the dimension and have no quarters.
- **Rollback:** go back to the version before. The schemas `brz_us_banks`, `slv_us_banks` and `gld_us_banks` can be deleted.
