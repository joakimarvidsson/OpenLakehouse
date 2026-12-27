# 0204. Publicly known security flaws, and which are used in attacks

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0194 (AI models), ADR-0134 (joins between domains)

## Context
Everybody who runs software asks which of its known flaws to repair first. Four public lists answer it together: what the flaw is and how bad (NVD), if it is used in attacks (CISA), how likely that is soon (EPSS), and what kind of
mistake is behind it (CWE). They are large, change each day, and write the same maker in many ways. New flaws a month went from 1,963 in January to 18,850 in December 2026, and the NVD does not analyze all of them any more, so
a list by severity alone is no longer enough.

## Decision
- A domain `vulnerabilities` with the pipeline `vulnerabilities_medallion`, and Gold in `gld_vulnerabilities`: `dim_flaw`, `dim_maker`, `dim_weakness`, five more tables by product, attack, month, maker and kind of mistake.
- **Only changed files are loaded.** The NVD has one file for each year with a checksum. A file whose text does not have that checksum stops the run.
- **Records are read one by one.** The file of 2026 has 700 MB of text. It is read with less than 100 MB of memory, without a new dependency.
- **What the maker says comes first.** The record of a flaw names maker and product as the maker reported them. Old records do not, and then the NVD's own names count.
- **One name for each maker**: without the legal form, and with the name at the NVD where both name one maker and agree in most flaws. This is learned from the data in each run, so there is no list to maintain.
- **A system that only ships a product does not count as its maker.** Old records of a flaw in OpenSSL also name Debian. `fct_flaw_product` has them with `is_main = false`.
- **The newest version of the score that a flaw has** counts (CVSS 3.1, 3.0, 4.0, then 2.0), first the one that is marked as primary. Version 2.0 has no critical ones, and the columns say so.
- Withdrawn flaws stay in Silver only.

## Licences
The NVD is a work of the US government. The list of CISA is CC0. EPSS is free to use and asks for credit. CVE and CWE are free to use with the copyright notice of The MITRE Corporation. The credit stands in the comment of each
table and on the dashboard. The notice of the NVD, that it does not endorse the product, stands there too.

## Checked
On 2026-12-27, on all records: 454,358 CVE numbers, 434,773 of them not withdrawn, 1,867 used in attacks, in two and a half minutes with 2.4 GB of memory at the most. Microsoft (397), Cisco (105) and Apple (99) have the most flaws
in attacks. The tests use 1,269 real records.

## What it cannot say
- **Many flaws do not make a bad maker.** Who looks for flaws and tells about them has more.
- If your own software has a flaw: no version numbers are loaded.
- `has_patch = false` does not say that there is no repair, only that the NVD has no link to one.
- Attacks are known since November 2021. Older flaws were added then, so days until known are only fair for flaws published later.

## Consequences
- The first run loads 250 MB. Later runs load the files of the last years nearly each day, about 60 MB.
- **Rollback:** go back to the version before. The schemas `brz_`, `slv_` and `gld_vulnerabilities` can be deleted. Nothing else reads them.
