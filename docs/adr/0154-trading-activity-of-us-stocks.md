# 0154. How US stocks and funds are traded, from the SEC

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0115 (real data only), ADR-0117 (company filings, and the contact that the SEC wants)

## Context
The SEC collects every order and trade at the US exchanges and publishes a table for each quarter since 2012: shares traded, trades, cancelled orders, hidden orders and small trades of
more than 4,800 stocks and exchange-traded funds on each day. Free sources of daily prices do not allow copies, so this is the only open data on single US stocks that we know of.

## Decision
- A second pipeline in `domains/filings`, `trading_medallion`, because it needs the same contact. It asks `www.sec.gov`, whose address is the new setting `OLH_SEC_FILES_URL`.
- It starts at the current quarter and goes back until it has as many as were asked for. The newest one is often not there yet, which is no error. A file that is known by its digest is
  not stored again; a file that changed replaces its quarter.
- Silver counts in shares. The files write thousands, and say so in the names of their columns: other names stop the run.
- The files have no totals. The SEC defines "lit" trades as all trades without those that met a hidden order, so all trades are `LitTrades` plus `Hidden`, and all shares are `LitVol` plus
  `HiddenVol`. Rates of hidden and of small trades are taken from the exchanges that tell them, as the SEC does.
- Gold has months of each stock, not days: `dim_security`, `fct_security_month` and `fct_market_day`. The ratios are those of the SEC's own reports, sums divided by sums. Days of each
  stock stay in Silver, which is large.

## Consequences
- Trades away from an exchange, which are many, are not in it, and there are no prices. The descriptions of the tables say so.
- A ticker symbol can go from one company to another. `dim_security` has the first and the last day. The names come from the SEC's list of today's symbols, so a symbol that is
  no longer traded has none. With the number of the company it joins to `gld_filings.dim_company`.
- **Rollback:** go back to the earlier version, or delete the schemas `brz_trading`, `slv_trading` and `gld_trading`. Nothing else reads them.
