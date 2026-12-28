"""SQL of the wealth pipeline. It runs in DuckDB on ``raw`` (Bronze), ``groups``, ``parts`` and ``items`` (names.py)."""

from __future__ import annotations

from .names import ENTER, TOTALS

# Amounts are in millions of dollars, the number of households and the least wealth or income are not.
_WHOLE = ", ".join(f"'{m}'" for m in (TOTALS["households"], *ENTER))
TYPED_SQL = f"""
SELECT category AS group_code, grouping,
       last_day(make_date(left(quarter, 4)::INT, 3 * right(quarter, 1)::INT, 1)) AS quarter_end, measure,
       try_cast(value AS DOUBLE) * CASE WHEN measure IN ({_WHOLE}) THEN 1 ELSE 1000000 END AS amount
FROM raw"""  # noqa: S608

# A group that has several parts is their sum. "All" is the sum of the groups by wealth.
WIDE_SQL = """
CREATE TABLE amounts AS
SELECT p.group_code, t.quarter_end, t.measure, sum(t.amount) AS amount
FROM typed t JOIN parts p ON p.part = t.group_code WHERE t.amount IS NOT NULL GROUP BY ALL"""

HOLDING_SQL = f"""
WITH totals AS (
    SELECT group_code, quarter_end, max(amount) FILTER (measure = '{TOTALS["assets"]}') AS assets,
           max(amount) FILTER (measure = '{TOTALS["debts"]}') AS debts,
           max(amount) FILTER (measure = '{TOTALS["households"]}') AS households
    FROM amounts GROUP BY ALL
)
SELECT a.group_code, i.item_code, a.quarter_end, g.grouping, g.group_name, i.item, i.kind, a.amount AS value_usd,
       a.amount / t.households AS per_household_usd,
       100 * a.amount / CASE i.kind WHEN 'asset' THEN t.assets ELSE nullif(t.debts, 0) END AS pct_of_group,
       100 * a.amount / nullif(w.amount, 0) AS share_of_all_pct
FROM amounts a JOIN items i USING (measure) JOIN groups g USING (group_code)
JOIN totals t USING (group_code, quarter_end)
JOIN amounts w ON w.group_code = 'All' AND w.quarter_end = a.quarter_end AND w.measure = a.measure
WHERE t.households > 0 ORDER BY 1, 2, 3"""  # noqa: S608

_TOTALS = ", ".join(f"max(amount) FILTER (measure = '{m}') AS {n}" for n, m in TOTALS.items())
QUARTER_SQL = f"""
WITH wide AS (
    SELECT group_code, quarter_end, {_TOTALS}
    FROM amounts GROUP BY ALL
),
owned AS (
    SELECT group_code, quarter_end, max(value_usd) FILTER (item_code = 'stocks') AS stocks,
           max(value_usd) FILTER (item_code = 'real_estate') AS homes,
           max(value_usd) FILTER (item_code = 'mortgages') AS mortgages,
           max(value_usd) FILTER (item_code = 'consumer_credit') AS consumer_credit,
           max(share_of_all_pct) FILTER (item_code = 'stocks') AS stocks_share
    FROM holdings GROUP BY ALL
)
SELECT w.group_code, w.quarter_end, year(w.quarter_end)::INT AS year, quarter(w.quarter_end)::INT AS quarter,
       g.grouping, g.group_name, w.households::BIGINT AS households,
       100 * w.households / a.households AS share_of_households_pct, w.net_worth AS net_worth_usd,
       100 * w.net_worth / a.net_worth AS share_of_net_worth_pct,
       w.net_worth / w.households AS net_worth_per_household_usd,
       100 * (w.net_worth / b.net_worth - 1) AS net_worth_change_1y_pct,
       w.assets AS assets_usd, w.debts AS debts_usd, 100 * w.debts / w.assets AS debts_of_assets_pct,
       o.homes AS homes_usd, o.stocks AS stocks_usd, o.stocks_share AS share_of_all_stocks_pct,
       o.mortgages AS mortgages_usd, o.consumer_credit AS consumer_credit_usd,
       w.quarter_end = max(w.quarter_end) OVER () AS is_newest
FROM wide w JOIN groups g USING (group_code) JOIN owned o USING (group_code, quarter_end)
JOIN wide a ON a.group_code = 'All' AND a.quarter_end = w.quarter_end
LEFT JOIN wide b ON b.group_code = w.group_code AND b.quarter_end = last_day(w.quarter_end - INTERVAL 1 YEAR)
    AND b.net_worth > 0
WHERE w.households > 0 ORDER BY 1, 2"""  # noqa: S608

# The source tells the least wealth or income of a group for the quarters of its surveys, every three years. Where a
# group is several of them, it is that of the lowest.
SUMMARY_SQL = f"""
WITH enter AS (
    SELECT p.group_code, arg_max(low, quarter_end) AS minimum_to_be_in_it_usd, max(quarter_end) AS minimum_quarter
    FROM (SELECT p.group_code, t.quarter_end, min(t.amount) AS low FROM typed t JOIN parts p ON p.part = t.group_code
          WHERE t.measure IN ({", ".join(f"'{m}'" for m in ENTER)}) AND t.amount > 0 AND p.group_code <> 'All'
          GROUP BY ALL) p GROUP BY 1
),
first AS (
    SELECT group_code, min(quarter_end) AS first_quarter, arg_min(share_of_net_worth_pct, quarter_end) AS share,
           arg_min(net_worth_per_household_usd, quarter_end) AS each
    FROM quarters GROUP BY 1
),
largest AS (
    SELECT group_code, arg_max(item, value_usd) AS largest_asset, max(pct_of_group) AS largest_asset_pct
    FROM holdings WHERE kind = 'asset' AND quarter_end = (SELECT max(quarter_end) FROM holdings) GROUP BY 1
)
SELECT q.group_code, q.grouping, q.group_name, q.quarter_end, q.households, q.share_of_households_pct, q.net_worth_usd,
       q.share_of_net_worth_pct, q.net_worth_per_household_usd, q.net_worth_change_1y_pct, q.assets_usd, q.debts_usd,
       q.debts_of_assets_pct, q.share_of_all_stocks_pct, l.largest_asset, l.largest_asset_pct,
       e.minimum_to_be_in_it_usd, e.minimum_quarter, f.first_quarter, f.share AS share_of_net_worth_first_pct,
       q.share_of_net_worth_pct - f.share AS share_change_points, f.each AS net_worth_per_household_first_usd
FROM quarters q JOIN first f USING (group_code) JOIN largest l USING (group_code) LEFT JOIN enter e USING (group_code)
JOIN groups g USING (group_code) WHERE q.is_newest ORDER BY g.sort_order"""  # noqa: S608
