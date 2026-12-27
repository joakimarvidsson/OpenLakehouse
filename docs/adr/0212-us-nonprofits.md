# 0212. US nonprofits

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0011 (contracts), ADR-0134 (joins)

## Context
Two million organizations of the USA pay no income tax: hospitals, universities, churches, foundations, unions and clubs. They take in more than 4 trillion dollars a year and are in none of the other sources, which know listed companies, startups and businesses by county. The Internal Revenue Service (IRS) publishes the list with field, revenue and assets every month.

## Decision
- A plugin `domains/nonprofits` loads the four files of the Exempt Organizations Business Master File. It is the newest list only: all four are replaced together, because an organization that moves can change its file.
- **Contact persons and streets are never stored**, not in Bronze either. Many small organizations are run from a home, and the two columns name a private person and that address. City and ZIP code are kept. The test data has the columns empty.
- Codes are in words: the field and activity from the taxonomy that the IRS prints in its guide, the section of the tax law, and the kind of charity.
- A number that is not told is empty. Churches and private foundations have no revenue in this list, and organizations below 50,000 dollars have zero.
- `fct_field_year` counts the organizations of today by the year they were recognized, and says that it is no count of all that were founded.
- The run stops when more than a tenth of the last list is gone, or an organization is there twice.

## Consequences
- On 2026-12-27: 1,990,059 organizations in 25 seconds, with a revenue of 4,457 billion dollars and assets of 11,641 billion.
- Revenue counts money twice when one organization gives to another, as in groups of hospitals. The columns say so.
- 29% have no field in the list. They are "Not told" and not left out.
- The list has the address of the head office, so a state with many head offices looks larger than its share of the work.
