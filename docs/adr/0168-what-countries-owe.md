# 0168. What households, companies and governments owe

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0137 (central banks, from the BIS), ADR-0164 (currencies, from the BIS)

## Context
There was the debt of the US government by day, and that of other governments by year. Nothing said what households and companies owe, although most financial crises began there.

## Decision
- A third pipeline in `domains/centralbanks`, `credit_medallion`, loads three more files of the BIS, whose terms are checked in ADR-0137: total credit, debt service ratios and credit gaps. 43
  countries, the euro area and four other groups, by quarter.
- **One wide row for each country and quarter.** The source has 32 kinds of series. A long table invites adding up percentages of different things, so each kind kept is a column with its unit in the name.
- **Kept: % of GDP and US dollars, adjusted for breaks.** The same figures in the money of the country or at purchasing power are left out before Bronze, and `gld_currencies` can convert.
- **The debt of a government has two values.** At face value it is known for all but one, at market value for 32 countries. `government_pct_gdp` is the face value. The BIS takes the market value for its
  own total where it has one, so `total_pct_gdp` is not the sum of the other columns there. The columns say so.
- **Groups are not countries.** `dim_country.is_group` marks the euro area, the G20 and others. Their codes are words (`G20`, `ADVANCED`), which no country has.
- **Checks use the BIS's own figures**: households and companies have to be the private debt, private and government debt the total, and the credit gap has to be measured from the same debt. The first
  two look at the newest four years of countries: before, the BIS smooths the breaks of each sector for itself, and parts differ from the whole by up to 15 points of GDP. On 2026-12-27 none of 688
  quarters differed.

## Alternatives
- The IMF's Global Debt Database: by year only, and its terms restrict commercial use.
- Central banks one by one: 43 sources, and the BIS made them comparable.

## Consequences
- Figures come about five months after the quarter.
- What debt costs is comparable with the past of a country, less so between countries, and it is there for 32 of them.
- `banks_share_pct` is empty for China before 2006, where the adjusted loans of banks are more than all debt.
- **Rollback:** go back to the version before. The schemas `brz_credit`, `slv_credit` and `gld_credit` can be deleted.
