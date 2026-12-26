# 0147. Auctions of US government debt

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0127 (US national debt), ADR-0146 (foreign holders)

## Context
Gold has what the US government owes, what it pays and who abroad holds it. Each week the Treasury sells new debt at auctions, and these show first when buyers ask for more interest
or stay away. The Treasury publishes every result.

## Decision
- **The debt pipeline loads them** into `gld_debt.fct_auction`, since 1993: amount, yield, bids for each dollar sold, and the shares of the three kinds of buyers since 2008. It joins
  to `dim_security`. Next to the yield is the change since the auction before of the same kind and length, and next to the demand the average of the six before.
- **Two services of the Treasury.** Fiscal Data has the whole history, but on December 26, 2026 its newest result was of October 15. TreasuryDirect has the newest 250 auctions, up
  to the working day before. The pipeline asks both, TreasuryDirect for 90 days, and an auction that both have counts once. On the 81 auctions that both had, every figure was
  the same.
- **A gap is noticed.** The Treasury never went more than eight days without an auction since 1993. Three weeks without one give a warning in the data checks. It does not stop the
  run, because the debt and its interest are still right.
- **An auction without a result is no mistake**: it is still to come, or was called off, as the one of September 11, 2001.
- **Tests are marked.** Now and then the Treasury sells 25 million dollars, a thousandth of the usual, only to its dealers. They have `is_test`, and no other auction is compared with
  them. In the first version of the dashboard, one looked as if nobody but dealers had wanted American debt in June 2019.
- An installation that has the debt already gets all auctions with its next run.

## Alternatives
- Only Fiscal Data: two months late now. Only TreasuryDirect: 250 auctions, less than a year.
- The results before 1993: the rest of the pipeline begins there.

## Consequences
- The pipeline also needs access to `www.treasurydirect.gov`. `OLH_TREASURY_DIRECT_URL` names a mirror.
- Yields of bonds that rise with consumer prices are above inflation, and floating rate notes have a margin instead of a yield. The column comments say so.
- **Rollback:** go back to the earlier version, which ignores the new rows. Delete `slv_debt.auctions` and `gld_debt.fct_auction` if you do not want to keep them.
