# 0165. Forecast any series, not only metrics

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0109 (forecasts of metrics)

## Context
Only a metric had a forecast. Inflation, exchange rates or the storage of gas are loaded, but nobody defines a metric for each of them, and the assistant guessed or refused when asked what comes next.

## Decision
- **The rows of any query can be forecast** if they have a date and a number: one value for each date, at least 10, at most 10,000. The methods, the test on the recent past and the range are those of
  ADR-0109. Whether the rows are days, working days, weeks, months, quarters or years is read from the dates.
- It is the button **What comes next?** under a result in the SQL editor, the tool `forecast_series` for the assistant and connected apps, and `POST /api/sql/forecast`.
- **The button sends the rows that the user sees.** The query does not run again, so the forecast fits the table above it, and it needs no other rights. The tool runs its query as the user.
- What cannot be forecast is refused with the reason: several values for a date (a country is missing in the filter), text, or too few rows.
- A last period that is not over yet is pointed out, not left out: a rate of this month is complete, a sum is not, and the rows do not say which one they are.

## Alternatives
- An open time-series model. Measured on 39 series of the loaded real data, 308 forecasts, by the error against repeating the last value (lower is better):

  | Method | Error | Range holds (goal 90%) |
  |---|---|---|
  | The methods of ADR-0109 | 0.94 | 85% |
  | Chronos 2 | 0.91 | 87% |
  | Chronos 3 base (473M) | 0.89 | 93% |

  The best of them is about 5% closer than the simple methods and needs 350 seconds on a processor for what they do in one.
  They need PyTorch in the API and a download of weights, and cannot say why. They may also have seen these public series in training, so their real lead can be smaller. Not a default for now.
- **How to measure them:** Chronos 3 shares what it sees between the series of one batch. With several cuts of the same series in a batch, it saw the future of the shorter ones, and its error seemed to be
  0.31. Each series has to be forecast alone. Chronos 2 gives the same with and without.

## Consequences
- It knows only the past values, not what is planned, and says so.
- **Rollback:** go back to the version before. Nothing is stored, and there is no migration.
