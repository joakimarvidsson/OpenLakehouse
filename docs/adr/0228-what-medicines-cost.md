# 0228. What medicines cost US pharmacies

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0175 (what Medicare and Medicaid spend)

## Context
`medicare_medallion` knows what the US government spends on a drug in a year, about 18 months later. What a medicine costs today, and how that changes, is in the weekly price lists of Medicaid (NADAC): what pharmacies pay for one tablet, milliliter or gram, since November 2013, in the public domain and without a key.

## Decision
- `domains/medicines` loads one file for each year and keeps the last list of each month. A price stays in the lists until a survey changes it, so the other lists would make four times the rows and say little more.
- The text for a product changes over the years. Products are followed by their National Drug Code, and the newest text is the name in all years.
- A medicine is one strength and form. Its price is the middle of all packages, with the lowest and highest beside it.
- **A change is that of the same packages.** When eye drops in single doses joined those in bottles, the middle price rose to 42 times, and nothing had become dearer. Changes compare only packages that are in both lists.
- The source says for a brand what its generic costs. `times_generic_price` shows it: 684 for Lipitor of 20 mg in December 2026.
- The source does not name that generic. A small model filled the gap from memory and called Ativan "atorvastatin". So the name is worked out: the generic whose price was the one given for the brand, at three or more different prices. 1,572 brands have one, and of the 686 in the newest list with a price of a generic only 10 have none, and the 70 weakest matches were read one by one and are right.
- What compares with today (changes and times the generic) is empty for a medicine that is not in the newest list.

## Consequences
- **The survey jumps.** From April 2024 to March 2025 the middle price of the same packages changed by -17%, +14%, -13%, +16% and -17% in single months, and by about 1% before and after. The source shows no reason. The figures stay as they are, and the columns, the table and the dashboard warn about those months.
- The prices are averages before discounts and not what patients pay. The columns say so. Real costs of brands are lower.
- Medicines that pharmacies do not sell, such as infusions in hospitals, are missing.
- The table of spending and the one of prices join by name only for brands, because the source has no code for the substance. There is no declared join.

## Alternatives considered
The comparison file of the source has each change of a price since 2021. It lacks the years before and medicines whose price did not change.
