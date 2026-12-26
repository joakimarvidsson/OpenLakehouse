# 0148. Filings and events of companies

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0117 and ADR-0130 (figures of companies)

## Context
Gold has the figures of every listed company. What happens between two reports was missing: a new chief executive, a cyber attack, layoffs, a bankruptcy. Companies have to tell the SEC
within four working days, on form 8-K, with a number for each kind of event. The list of filings that the SEC publishes for each company has these numbers.

## Decision
- **The filings pipeline loads the list** for the largest companies, 300 unless you choose another number, in each run. New filings are appended to Bronze; a filing never changes, a
  correction is a filing of its own.
- **`gld_filings.fct_company_filing`** has each filing with its form in plain words: reports, events, trades of insiders, large shareholders, offers of securities.
- **`gld_filings.fct_company_event`** has one row for each event, and `gld_filings.dim_event` says what the number means, and whether it is nearly always bad news. The names are our
  own short words for those of the SEC. A number that is not on our list gets a row by itself, so that nothing gets lost.
- Both join to `dim_company`, so events can be counted by state and industry.
- **`dim_company.filings_since`** says how far back the filings of a company go. The SEC lists the last 1000, or one year if that is more, so banks that sell notes every day go back
  one year, and others ten. Counting over years only makes sense after that day.
- The dashboard **Companies overview** shows bad news of twelve months, the events of one company, and how many companies changed their management.

## Alternatives
- The full text of each report from `www.sec.gov`: 300 companies file 30,000 documents. The link is in the table.
- What insiders bought and sold: it is in the documents, not in the list. A possible next step.
- The older parts of the list: one or more requests for each company, for years that few people ask for.

## Consequences
- A run asks the SEC once more for each of the largest companies, 300 requests or about two minutes. `filings: false` leaves it out.
- A notice about the listing (3.01) is often only a move to another exchange, as of Walmart in 2025, so it does not count as bad news.
- **Rollback:** go back to the earlier version, which ignores the new tables. They stay and can be deleted. The column `filings_since` stays empty then.
