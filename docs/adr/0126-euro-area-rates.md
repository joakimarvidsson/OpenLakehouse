# 0126. Interest rates of the euro area next to those of the US

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0123 (US rates), ADR-0116 (exchange rates of the ECB)

## Context
ADR-0123 named the rates of the euro area as the next step. The European Central Bank estimates each working day since September 6, 2004 what government bonds of the
euro area pay ([yield curves](https://www.ecb.europa.eu/stats/financial_markets_and_interest_rates/euro_area_yield_curves/html/index.en.html)), without a key. Next to the
US rates they say how money flows between the two, and how much more governments with a lower credit rating pay.

## Decision
- **Two more curves in the same tables**, not a new pipeline: `euro_aaa` for the governments with the best rating and `euro_all` for all of them, 11 maturities each.
  `dim_maturity` has a new column `area`.
- **Par yields**, because the Treasury publishes these too. The ECB shows its spot rates first, which are a little different.
- **The table of the curve stays one row for each working day in the US**, with new columns for the euro area and two distances: the US minus the euro area, and all
  governments minus the best rated. The ECB publishes a day later, so the newest day has no euro rates yet.
- **An installation that has only US rates loads all of the euro area on its next run**, because each area has its own newest day.
- **Three decimals stay of ten**, which is a tenth of a basis point. Bronze has all of them.
- **`euro_area: false` leaves the ECB out**, for networks that reach only the Treasury.

## Alternatives
- Rates of single countries, such as Germany and Italy: the ECB has them only once a month.
- All 366 maturities of the ECB: they come from the same formula, so more of them say nothing new.

## Consequences
- The pipeline needs access to `data-api.ecb.europa.eu`, as the exchange rates do. `OLH_EURO_YIELDS_URL` names a mirror.
- The two sources calculate slightly differently, so a distance of a few basis points between the US and the euro area means little.
- **Rollback:** run with `euro_area: false`, and delete the rows with `curve LIKE 'euro%'` from `slv_yields.rates`. The next run builds Gold without them. The new
  columns can stay empty.
