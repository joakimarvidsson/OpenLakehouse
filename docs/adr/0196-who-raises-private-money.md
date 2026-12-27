# 0196. Who raises private money in the USA, from the SEC

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0117 (company filings, and the contact that the SEC wants), ADR-0195 (trades of insiders)

## Context
Startups, funds and other companies that sell shares, debt or stakes in the USA without a public offering must send the SEC a short notice (Form D) within 15 days of the first sale. The
SEC publishes the notices as one file for each quarter since 2008, about 16,000 of them. It is the only free and complete source on who raises private money. But a notice has the sum
since the start of the offering, later notices repeat it, and two of three come from funds, which collect money to invest it in the others. Sums over the raw rows are far too high.

## Decision
- A fifth pipeline in `domains/filings`, `offerings_medallion`, with the same contact. It reads three of the six tables: notices, issuers and offerings.
- The tables of the people behind an offering, who signed it and who sells it are never read, nor are streets and telephone numbers.
- All notices of an offering have the same number at the SEC. What a notice adds is what was sold beyond the most that any earlier notice of it said (`raised_usd`). If the first notice is
  not loaded, or came more than a year after the first sale, as with funds and insurers that sell for decades, that is not known. It stays empty, and the months say how many notices that are.
- An amount is doubtful (`is_doubtful`) if the next notice of the offering has less than a tenth of it, if a fund goes from less than one to more than 100 billion dollars at once, or above 1,000 billion dollars for a fund and 200 billion for a company.
- Funds of one family report the same money several times. The same amount of at least 100 million dollars from another fund in the same city and quarter is marked (`is_repeat`).
- Months have the money of first notices (`raised_usd`) apart from what later ones add (`added_later_usd`). How much of the latter is known depends on the quarters loaded: with three
  years of them it seemed to grow from 24 to 300 billion dollars a quarter for funds. And money market funds report every dollar that comes in, also if it leaves the next day.
- Months leave out repeated amounts and those paid for a merger. Funds and companies are never added up (`who`).
- The place is the state or country of the office, so months by state fit the maps.

## Consequences
- The money of first notices is less than all money raised, because many offerings go on for months. It compares between months, industries and states.
- Nobody checks the notices, and some are made up. The largest should be looked up.
- A company that raises money without a notice, or sends it late, is missing.
- What an old fund raised before its first notice is in no month.
- Two funds of the same city that raised exactly the same large amount count once.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_offerings`, `slv_offerings` and `gld_offerings`. Nothing else reads them.
