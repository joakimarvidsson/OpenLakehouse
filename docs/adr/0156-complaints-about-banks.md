# 0156. Complaints about banks and lenders, from the CFPB

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0013 (pipeline plugins), ADR-0140 (US banks)

## Context
We have the figures of every US bank, but nothing about how they treat their customers. The Consumer Financial Protection Bureau has published every complaint since December 2011, more than
20 million, under CC0, and its service counts them without a key. Two million came in the third quarter of 2026 alone, and nine of ten are about credit reports.

## Decision
- A new plugin `domains/complaints` asks for numbers, not for single complaints: for each quarter and product, how many by company, state, problem and answer. That is about 12 questions a
  quarter instead of gigabytes, and what people wrote is never loaded.
- **By product everywhere**, because credit reports would hide all else.
- The Bureau renamed its products in 2017, 2023 and 2026. `dim_product` has ten products under one name for all years. A name that is new goes to "Others" with a warning.
- Only quarters that ended at least 30 days ago: a complaint is published after 15 days at the latest, and half a quarter looks like a fall.
- The numbers of a product have to add up to its total in every table, up to one in a thousand that names no problem, and the products exactly to all complaints.
  Otherwise the run stops and Gold stays as it was.
- `dim_state` is a location dimension with the people of each state, so that `per_100k_people` can compare Texas with Vermont.

## Consequences
- Complaints are no sample of all customers, large companies have more of them, and nobody checked who is right. The descriptions of the tables say so, for people and for the assistant.
- Companies have the names of the CFPB, which are often those of a holding. They do not join to `gld_us_banks.dim_bank`.
- The first run asks for five years and takes some minutes. The weekly refresh asks for the last four quarters again, because companies still answer.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_complaints`, `slv_complaints` and `gld_complaints`. Nothing else reads them.
