# 0109. Forecast a metric from its own past

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0096 (metrics defined once), ADR-0107 (what is usual)

## Context
"What will signups be next month?" is a common question. A language model that is asked for a number makes one up. A forecast is only useful when it says
how far off it may be.

## Decision
- A few simple methods forecast the recent past from what came before it: the last value, an average, a trend that fades out, and with enough history
  the same day of the week or month of the year, alone and with the trend. The one that was closest makes the forecast. A less simple method must be at
  least 5% closer.
- Its errors on the recent past give the range, which held about 9 of 10 values there, and the text "off by 6.5%".
- The period that is not complete yet comes first, as a whole. If the data is older than that, the forecast starts after the newest data and says so.
- Fewer than 10 complete periods, or a forecast longer than half the past, is refused with the reason.
- It is on the page of a metric under **What comes next**, in the API, and as the tool `forecast_metric` for the assistant and connected apps.

## Alternatives
- An open time-series model such as Chronos or TimesFM: often better on long and irregular series, but it needs PyTorch and a download of weights in the
  API, and people cannot follow why it says what it says. The tests on the past stay the same if one is added as another method.
- A statistics package: its automatic methods need a compiler at run time for about the same methods.

## Consequences
- It knows only the past values, not holidays or what is planned, and says so.
- **Rollback:** revert the change. Nothing is stored, and there is no migration.
