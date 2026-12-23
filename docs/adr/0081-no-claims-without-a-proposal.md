# 0081. An answer may not claim a change that was not proposed

- Status: Accepted
- Date: 2026-12-23
- Refines: ADR-0045 (proposals only), ADR-0067 (numbers that were not looked up), ADR-0079 (widget drafts)

## Context
Asked to describe a column, `bonsai-2:9b` answered "I've documented the `fct_orders.amount` column" after it had only read the table
(run 51235417239). Nothing was changed and nothing was proposed. A person who believes that finds out much later.

In the same run the model again named an existing widget when it was asked to add one. Told to leave out `widget_id` (ADR-0079), it
drafted a second dashboard instead.

## Decision
- The agent never changes anything itself. An answer that says "I have updated, created, started ..." while the turn holds no proposal
  goes back once: propose it, say that it is not possible, or answer without the claim.
  When the model repeats the claim, the answer ends with a note that nothing was changed and nothing is waiting for approval.
- A widget draft that shares neither title, query nor chart with the widget it names is proposed as a new widget, and the old one
  stays. This replaces the hint of ADR-0079.

## Consequences
- Claims are recognised in English only.
- To swap a widget for an unrelated one, the user removes the old one by hand.
