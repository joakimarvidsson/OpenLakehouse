# 0146. Foreign holders of American securities

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0131 (US national debt), ADR-0133 (maps of countries)

## Context
The national debt, its interest, Treasury yields and countries are in Gold. Who lends the money was missing. The US Treasury publishes it each month in its Treasury International
Capital (TIC) system: what investors of 80 countries hold of US government debt, American stocks and bonds, and what Americans hold of theirs. The government's catalogue lists
the data [under CC0](https://catalog.data.gov/dataset/treasury-international-capital-tic-u-s-transactions-with-foreign-residents-in-longterm-sec/resource/e89c7fd9-139a-4c41-a503-2a712d1b6d98).

## Decision
- **One pipeline**, `foreign_holdings_medallion`, loads three text files (2 MB, no key): American securities held abroad, foreign securities held by Americans, and US government
  debt held abroad. A file that is loaded already is not stored again.
- **Countries get their ISO codes.** The Treasury has its own codes of five digits. The plugin has a list from them to codes of three letters, so that the tables join to
  `gld_countries.dim_country` and draw on a map. A country that is not on the list is set aside with the reason, and the run stops when that is 5% of the rows.
- **Totals are apart.** The files mix countries with regions, organisations and kinds of holders. The world, the euro area and the European Union are in the location dimension with
  `is_group`. Foreign central banks and private investors have a table of their own, `fct_sector_month`. The sums of regions stay in Silver.
- **"n.a." is no mistake.** The Treasury does not publish some values, for example to protect a single investor. They are empty in Gold, and not among the rows set aside.
- **Checks before Gold is written**: the regions add up to all countries, those with the organisations to the world, and bonds with bills to all government debt. If not, the run
  stops and Gold stays as it was.
- The dashboard **Foreign holders of US securities** has two maps of the world.

## Alternatives
- The older list of major holders (`mfhhis01.txt`, since 2000): 35 countries, other rules before and after 2011 and 2023, and debt only. The three files have one set of rules.
- The yearly survey of holdings: more exact, and a year late.

## Consequences
- A holding counts where the account is, not where the owner lives. Belgium, Luxembourg, the Cayman Islands and the United Kingdom hold much for others. The comments of the tables
  say so.
- Holdings are of the last day of a month. Adding them up over months would be wrong, and the comments say that too.
- In June 2021 the debt held abroad jumps by 374 billion dollars, four times as much as in any month around it, in many countries at once. We did not find the reason in the notes of
  the Treasury, suspect a correction of the series, and keep the figures as they are.
- **Rollback:** an earlier version does not know the pipeline. Its tables stay and can be deleted.
