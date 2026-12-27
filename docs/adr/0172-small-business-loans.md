# 0172. Two million small business loans and how they ended

- Status: Accepted
- Date: 2026-12-27

## Context
The platform has the banks, the credit and the interest rates of countries, but nothing on single loans. The question that a data team in finance asks first, "who does not pay back?", needs loans with their
outcome. The US Small Business Administration (SBA) publishes every loan that it backed since October 1990, in the public domain, with the outcome.

## Decision
- A new plugin `domains/loans`, `loans_medallion`, loads the files "7(a) & 504 FOIA": six files, 2.2 million loans, a new edition after each quarter. The catalogue of the site names the files, because their
  names change with each edition. They have to cover every fiscal year since 1991 without a gap.
- **The borrower is not stored.** The files have the name and address, and many borrowers are single persons. These columns are left out when a file is read, before Bronze. State, county and
  congressional district of the business stay.
- **One row for each loan** (`fct_loan`), and the same figures by year, state, industry, lender and franchise, counted from it with one expression.
- **`charged_off_pct` is the share of the loans that were paid out**, not of all that were approved: one in seven is cancelled before any money flows.
- **`fct_age` compares years fairly.** Loans of 2024 look safer than those of 2014 only because they are younger. The table has the share that had failed 1, 2, 3 ... years after the approval, and only once all
  loans of a year are that old. That shows 2007: 13% had failed after three years, against 1.3% of 2013.
- **A new edition replaces the table in one commit**, a file at a time, so that people never see a mix, and the memory never holds all loans.
- **Unlikely values:** an interest rate of 0, or of 30 and 56 percent, is a typing error and becomes empty. Three rows without an amount are set aside.

## Alternatives
- Mortgages of Fannie Mae or Freddie Mac: need an account, and forbid to pass the data on.
- Loans of online lenders: the files that circulate have no licence.
- Register of legal entity identifiers (GLEIF): CC0, but the download binds the user to terms with a contractual penalty. A person has to decide that.

## Consequences
- The SBA does not say how loans stand that are still being repaid, only "exempt".
- Old loans are listed under the bank that has them now, not the one that gave them.
- The age of a business is not reliable: before 2018 most lenders sent the same category.
- **The term gives the outcome away.** 91% of the loans that failed have a term that is not a number of whole years, against 16% of the others: the SBA seems to put the months that a loan lasted there. A
  model that sees the term finds four of five failures among a tenth of the loans, and hardly any without it. The column says so.
- A loan has no number, so a loan cannot be followed from one edition to the next. The older editions stay in the snapshots of the table.
- **Rollback:** go back to the version before. The schemas `brz_loans`, `slv_loans` and `gld_loans` can be deleted.
