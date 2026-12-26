# 0117. Real yearly figures of US companies from the SEC

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0011 (Pandera contracts), ADR-0013 (pipeline plugins)

## Context
The maintainer asked for more real sources and named the filings that US companies send to the Securities and Exchange Commission (SEC). They are
[free to access and reuse](https://www.sec.gov/about/webmaster-frequently-asked-questions). The SEC asks programs to name who runs them, with an
e-mail address, and to send at most 10 requests a second.

## Decision
- **Source:** the SEC's *frames*. One answer has one figure of one period for every company, so three years of eleven figures are 55 requests and take about
  20 seconds. The alternative, one file for each company, would be thousands of requests.
- **Gold is a star schema.** `gld_filings.fct_company_year` has revenue, profit, cash flow, assets, equity, margin and growth, and a link to the filing.
  `gld_filings.dim_company` has name, state, region and country, and for the largest companies also ticker, industry and city.
- **Ticker, industry and city cost a request for each company.** So only the 300 largest by revenue get them (`details`), and a company is asked for again
  after 30 days.
- **Each installation says who it is.** `OLH_SEC_CONTACT` is empty at first, and the pipeline then refuses to start and says what to set. We do not ship an
  address: it would name the wrong person, and the SEC blocks programs by it. The address goes to `OLH_SEC_URL` only, and into no table.
- **Revenue is the first of four names that a company uses** (`Revenues`, net of interest expense, contracts without tax, contracts with tax), because the
  accounting taxonomy has no single one.
- **A year is replaced as a whole.** Companies correct earlier years in later filings, and the SEC answers with the newest figure. What was withdrawn goes away.
- **Figures that cannot be right are set aside with a reason**: periods that are not a year, and amounts larger than any company has. Such mistakes
  are in the filings themselves, 82 of 189,226 figures when we looked.
- **Tests use real figures** of 13 companies, recorded once. A weekly workflow asks the SEC itself when the repository secret `SEC_CONTACT` is set.

## Alternatives
- The SEC's quarterly zip files of all statements: complete, but large, and on a host that refuses some networks.
- A client library for EDGAR: a dependency for three simple requests.

## Consequences
- The pipeline needs access to `data.sec.gov`. `OLH_SEC_URL` names a mirror.
- The first year that was loaded has no growth, because the year before is missing.
- Banks and insurers do not report an operating income, and some companies use names of their own. Such values are empty, not zero.
- Earnings per share are as reported, so a share split makes a jump.
- This is information from filings, not advice, and nothing here trades.
- **Rollback:** delete the schemas `brz_filings`, `slv_filings` and `gld_filings`. Nothing else reads them.
