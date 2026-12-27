# 0193. Rules and executive orders of the US government

- Status: Accepted
- Date: 2026-12-27

## Context
The other pipelines say what happens to prices, banks, air and health. Many of these change because a rule changes. The US government publishes every rule, every plan for one and everything a president signs in a daily
journal, the Federal Register. It has an interface without a key, anybody may reproduce its material without restriction, and agencies have to sum up each rule in plain words: text that people and the assistant can search.

## Decision
- A new plugin `domains/regulations`, pipeline `regulations_medallion`: rules and proposed rules since 2015 (`first_year` goes back to 1995), all presidential documents since 1994, and the number of notices.
- **`fct_document` has one row for each document**, with title, summary, agency, department, dates, whether it is significant, and the address of the whole text. The text itself is not loaded.
- **Asked for by month and year.** One question gives at most 2,000 documents. The pipeline compares what it got with the count that the source gives, and stops when a list is cut off.
- **Periods of the last 100 days are asked for again**, because the source still completes them.
- **Executive orders are counted by their numbers.** The numbers have no gap, so a missing one shows that something was not loaded, and the run stops. Three orders were printed again with a correction and count once.
- **A department has the rules of all its agencies, each once.** So agencies must never be added up, and the table says it.
- Corrections (`C1-2026-12345`) are there and marked, and no table counts them, except for the counts of the source by month.
- `is_significant` is empty where the source does not tell it, which is half of the rules.

## Checked
On 2026-12-27: 71,182 documents in a minute. Executive orders since 1994: 291 of George W. Bush, 276 of Barack Obama, 162 of Joseph R. Biden Jr. and 518 of Donald Trump in both terms so far, 225 of them in 2025. In the
12 months to November 2026 the government made 2,918 rules.

## What it cannot say
- How much a rule costs or whether it is still in force. A court or a later rule may have ended it.
- What notices say: 21,000 a year are only counted.
- The count of Bill Clinton lacks 1993. Rules and notices of 1994 are mostly missing in the source, so months begin in 1995.
- One document of 1994 ends 43,002 pages before it begins in the source. Its pages are left empty.

## Alternatives
- The bulk files of the Government Publishing Office: the whole text as XML, 100 times as much, without summaries as fields.
- regulations.gov: has the comments, but needs a key for each user.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_regulations`, `slv_regulations` and `gld_regulations` can be deleted.
