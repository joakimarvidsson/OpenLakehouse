"""SQL of the trading activity (ADR-0154). ``{raw}`` and ``{days}`` are tables."""

from __future__ import annotations

# Our name of each figure, its column in the file or their sum, and what it is. Volumes come in thousands of shares. The
# file has no totals. The SEC defines its "lit" trades as all trades without those that met a hidden order, so the two
# together are all of them. Hidden and small trades each have their own total, of the exchanges that tell them.
COUNTS = {
    "cancels": ("cancels", "Orders cancelled, all or a part"),
    "trades": ("littrades+hidden", "Trades, with those that met a hidden order"),
    "visible_trades": ("littrades", "Trades that met an order that everybody could see"),
    "odd_lot_trades": ("oddlots", "Trades of fewer shares than a round lot"),
    "trades_where_odd_lots_known": ("tradesforoddlots", "Trades at the exchanges that tell small ones"),
    "hidden_trades": ("hidden", "Trades that met a hidden order"),
    "trades_where_hidden_known": ("tradesforhidden", "Trades at the exchanges that tell hidden ones"),
    "ordered_shares": ("ordervol", "Shares in all orders"),
    "traded_shares": ("litvol+hiddenvol", "Shares traded"),
    "visible_shares": ("litvol", "Shares traded against orders that everybody could see"),
    "odd_lot_shares": ("oddlotvol", "Shares in trades of fewer shares than a round lot"),
    "shares_where_odd_lots_known": ("tradevolforoddlots", "Shares traded at the exchanges that tell small trades"),
    "hidden_shares": ("hiddenvol", "Shares traded against hidden orders"),
    "shares_where_hidden_known": ("tradevolforhidden", "Shares traded at the exchanges that tell hidden trades"),
}
RANKS = {
    "size_rank": "mcaprank",
    "turnover_rank": "turnrank",
    "volatility_rank": "volatilityrank",
    "price_rank": "pricerank",
}


def _number(columns: str) -> str:
    """A column, or the sum of a column and others that may be empty."""
    first, *more = (f"try_cast({c} AS DOUBLE)" for c in columns.split("+"))
    unit = " * unit::DOUBLE" if "vol" in columns else ""
    return "(" + " + ".join([first, *(f"coalesce({c}, 0)" for c in more)]) + f"){unit}"


_NEEDED = ("cancels", "trades", "visible_trades", "ordered_shares", "traded_shares")
_BELOW = " OR ".join(f"{c} < 0" for c in COUNTS)
_TYPED = ",\n    ".join(
    [f"{_number(file)} AS {ours}" for ours, (file, _) in COUNTS.items()]
    + [f"try_cast(try_cast({file} AS DOUBLE) AS INTEGER) AS {ours}" for ours, file in RANKS.items()]
)
DAY_SQL = f"""
WITH typed AS (
  SELECT upper(trim(raw.ticker)) AS ticker, try_strptime(trim(date), '%Y%m%d')::DATE AS trade_date,
    CASE upper(trim(security)) WHEN 'STOCK' THEN 'Stock' WHEN 'ETF' THEN 'Fund' WHEN 'ETP' THEN 'Fund' END AS kind,
    quarter, {_TYPED},
    to_json(raw) AS record, _batch_id, _ingested_at
  FROM {{raw}} AS raw
), judged AS (
  SELECT *, row_number() OVER (PARTITION BY ticker, trade_date ORDER BY traded_shares DESC NULLS LAST) AS n FROM typed
)
SELECT * EXCLUDE (n), CASE
  WHEN coalesce(ticker, '') = '' THEN 'no ticker symbol'
  WHEN trade_date IS NULL THEN 'no date'
  WHEN year(trade_date) || '-Q' || quarter(trade_date) <> quarter THEN 'a day of another quarter'
  WHEN kind IS NULL THEN 'neither a stock nor a fund'
  WHEN {" OR ".join(f"{c} IS NULL" for c in _NEEDED)} THEN 'a figure is missing'
  WHEN {_BELOW} THEN 'a figure below zero'
  WHEN n > 1 THEN 'there twice'
END AS reason
FROM judged
"""

# The SEC knows the names of today's symbols only. A symbol that is no longer traded may belong to another company now,
# so it gets no name. The two files write the classes of shares in different ways: BRK.B and BRK-B.
SECURITY_SQL = """
WITH seen AS (
  SELECT ticker, arg_max(kind, trade_date) AS kind, min(trade_date) AS first_day, max(trade_date) AS last_day,
    count(*) AS days, arg_max(size_rank, trade_date) AS size_rank
  FROM {days} GROUP BY ticker
), named AS (
  SELECT regexp_replace(upper(ticker), '[^A-Z0-9]', '', 'g') AS letters, trim(name) AS name, exchange,
    lpad(cik, 10, '0') AS company_id
  FROM {symbols} WHERE _ingested_at = (SELECT max(_ingested_at) FROM {symbols})
  QUALIFY row_number() OVER (PARTITION BY letters ORDER BY ticker) = 1
)
SELECT s.ticker, n.name, s.kind, n.exchange, n.company_id, s.first_day, s.last_day, s.days, s.size_rank
FROM seen s LEFT JOIN named n ON n.letters = regexp_replace(s.ticker, '[^A-Z0-9]', '', 'g')
  AND s.last_day >= (SELECT max(last_day) FROM seen) - 10
ORDER BY s.ticker
"""

_RATIOS = """
  sum(cancels) / nullif(sum(visible_trades), 0) AS cancels_per_trade,
  100 * sum(visible_shares) / nullif(sum(ordered_shares), 0) AS traded_of_ordered_pct,
  100 * sum(hidden_trades) / nullif(sum(trades_where_hidden_known), 0) AS hidden_trades_pct,
  100 * sum(hidden_shares) / nullif(sum(shares_where_hidden_known), 0) AS hidden_shares_pct,
  100 * sum(odd_lot_trades) / nullif(sum(trades_where_odd_lots_known), 0) AS odd_lot_trades_pct,
  sum(traded_shares) / nullif(sum(trades), 0) AS shares_per_trade"""

MONTH_SQL = f"""
WITH months AS (
  SELECT ticker, last_day(trade_date) AS month_end, count(*) AS days, sum(traded_shares) AS shares_traded,
    sum(traded_shares) / count(*) AS shares_traded_per_day, sum(trades) AS trades, sum(cancels) AS cancels,{_RATIOS}
  FROM {{days}} GROUP BY ticker, last_day(trade_date)
)
SELECT m.*,
  100 * (m.shares_traded_per_day / nullif(b.shares_traded_per_day, 0) - 1) AS change_1m_pct,
  100 * (m.shares_traded_per_day / nullif(y.shares_traded_per_day, 0) - 1) AS change_1y_pct
FROM months m
LEFT JOIN months b ON b.ticker = m.ticker AND b.month_end = last_day(m.month_end - INTERVAL 1 MONTH)
LEFT JOIN months y ON y.ticker = m.ticker AND y.month_end = last_day(m.month_end - INTERVAL 1 YEAR)
ORDER BY m.month_end, m.ticker
"""

MARKET_SQL = f"""
SELECT trade_date, kind, count(*) AS securities, sum(traded_shares) AS shares_traded, sum(trades) AS trades,
  sum(cancels) AS cancels,{_RATIOS}
FROM {{days}} GROUP BY trade_date, kind ORDER BY trade_date, kind
"""
