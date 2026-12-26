# Can a second delivery change historical exchange-rate features?

From the repository root, run the [replay](../scripts/ecb_replay.py) with Python 3.12+
and uv. The first invocation can download locked packages. It uses an isolated environment
for the markets plugin and leaves the workspace environment unchanged.

```sh
uv run --isolated --locked --no-dev --package openlakehouse-markets python scripts/ecb_replay.py
```

With those packages cached, repeat offline. The JSON results should match.

```sh
uv run --isolated --offline --locked --no-dev --package openlakehouse-markets python scripts/ecb_replay.py
```

The full market tests also need the workspace development dependencies.
After `uv sync --locked`, run `uv run --locked --offline pytest domains/markets/tests -q`.

The source is the European Central Bank's [recorded euro reference rates](../infra/compose/fixtures/ecb_rates.csv).
Rates are unchanged. Arrival times and batch identifiers simulate two deliveries.
Returns, volatility and labels are derived locally. No account, live feed or Docker stack is required.

The second delivery arrives first in the input. The production SQL selects the newest delivery by ingestion time.
3,780 delivered rows resolve to 1,890 observations across 15 currency pairs, with identical features after replay.

Recomputing through 28 March 2024 alone preserves 945 historical rows when later observations arrive.
The five trailing labels per currency mature, giving 75 newly available outcomes. The comparison allows
absolute roundoff of 1e-12 only for rolling volatility and moving-average ratios. Other inputs and null
positions must match exactly. This checks one historical cutoff and duplicate delivery in memory.
It does not establish revision handling, publication-time availability or durable Iceberg recovery.

The replay checks all 1,815 available five-session returns against the corresponding
Silver rates with absolute tolerance 1e-12. It also requires null labels for the final
five observations of each currency at both cutoffs. Two identical SQL runs can agree
even when their formula is wrong, so this check uses Python arithmetic independently.

The source check reads the recorded CSV independently of the application parser.
For each observation, the pair, date, quote currency and numeric rate must match Silver.
Gold must retain every Silver key and its exact closing rate, even when the calculated returns are correct.
This catches a uniform scale error that leaves percentage returns unchanged. The bundled
sample has a numeric rate on every row. This check is specific to that sample.
