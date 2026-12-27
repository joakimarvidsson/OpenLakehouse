# 0195. What insiders buy and sell of their own company, from the SEC

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0117 (company filings, and the contact that the SEC wants), ADR-0155 (what large investors hold)

## Context
Directors, officers and owners of more than 10% of a US listed company must report their trades with its shares to the SEC within two business days. The SEC publishes the reports as
one file for each quarter since 2006. Most of the trades are pay and tax, reports are corrected later, some prices are typed wrong, and funds that act together report one purchase
several times. Sums over the raw rows are therefore wrong.

## Decision
- A fourth pipeline in `domains/filings`, `insiders_medallion`, with the same contact. It reads the SEC's page for the addresses, because their folder changes, and follows links on the
  SEC's own site only.
- Where people live, their signatures and their footnotes are in the files and are never stored, not even in Bronze. Names and titles are, since the law makes them public for this purpose.
- Of the people who sign a report together, an officer or a director stands for it, so that each trade counts once.
- A corrected report replaces the trades that it repeats: the same person, company, day, kind and security. Silver keeps both, Gold only the newest.
- `dim_trade_kind` says what the SEC's codes mean and which are at the market. Months add up only those, for directors and officers apart from large owners.
- Some reports have the total in place of the price: the first run on the SEC's files had a purchase for 24 billion dollars at a coffee chain, which was one of 180,000. And a foreign
  company counted shares of which many make one receipt, with the price of the receipt. So a trade has no value (`is_price_doubtful`) if its price is 25 times above the usual one
  of the same security and quarter (or below, for purchases and sales: an option may cost little), or above 10,000 dollars (only class A of Berkshire Hathaway costs that much), or if somebody traded more than 200 million of the security at more than
  a dollar in that quarter, or if it is for more than 100 billion dollars. The row stays.
- The same purchase with the same number of shares left, reported once more, is marked (`is_repeat`) and left out of the months.
- Options and other derivatives are not loaded, only what happens to the shares when they are used.

## Consequences
- A correction that changes the day or the kind of a trade does not find what it corrects, and both stay.
- A real sale of more than 200 million shares has no value either. They are rare.
- Whether a trade was planned before (rule 10b5-1) is known since April 2023, and for a whole report.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_insiders`, `slv_insiders` and `gld_insiders`. Nothing else reads them.
