# 0176. Money in US election campaigns

- Status: Accepted
- Date: 2026-12-27

## Context
The Federal Election Commission (FEC) publishes what every campaign for Congress and President raises and spends, as works of the US government, without a key. The files are often used and often misread: some
campaigns are in them twice, some not at all, and some are inventions of whoever filed them.

## Decision
- A new plugin `domains/elections`, `elections_medallion`, loads five files for each two-year cycle since 2008 and the FEC's list of false and fictitious filings. A file is downloaded only when it changed.
- **No private donors.** The law forbids to use their names for sales or to ask for gifts. The file with their gifts is not loaded. Treasurers, addresses, employers and people who were paid are dropped before
  Bronze, against the usual rule that Bronze has everything.
- **Made-up filings are marked by the FEC's own list,** by the id of the candidate or of the committee. In 2020 a single one of them claims 4.8 billion USD, more than half of what all real campaigns raised. They
  stay visible with `is_made_up` and are in no total. If a campaign above 3 billion USD appears that is not on the list, the run stops.
- **Each campaign counts once.** Two candidate ids can have the same committee, such as Biden and Harris in 2024, or a member of the House who runs for the Senate. `is_main` picks the one who runs in the cycle, then
  the higher office. What outside groups spent for or against the other id still counts, because they are different payments.
- **A campaign that became a PAC** is missing in the summary of the candidates. That of Trump in 2024 stands there with 29,134 USD, and raised 496 million. When the candidate's own committee has clearly more in the summary
  of the committees, those figures are taken, and `basis` says it. They include what the committee raised after it changed.
- **Outside spending is compared with a second file.** For cycles that are over for more than a year, the payments of the committees must be within 15% of their own summaries. They are within 9%.

## Alternatives
- The API of the FEC: needs a key for more than a few calls, and has the same data.
- The list of independent spending (`independent_expenditure_<year>.csv`): has each notice and its corrections, so it counts much twice.
- Rules of our own to find made-up filings, such as gifts that are larger than the total: found only a part of them, and real campaigns that had made a typing error.

## Consequences
- Sums over committees mean nothing: they give to each other. The comment of the table says it.
- Payments of the last weeks before an election arrive months later than the summaries. On 2026-12-27 the payments of 2026 have 2.0 billion USD of outside spending, the summaries 3.9 billion.
- About 1% of the payments name a candidate that does not exist, mostly typing errors. They are set aside.
- **Rollback:** go back to the version before. The schemas `brz_elections`, `slv_elections` and `gld_elections` can be deleted.
