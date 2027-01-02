"""Native dashboards (ADR-0020): widget validation, parameter binding, refresh with the caller's role, result cache.

Security rules (enforced here, not in the UI):

* A widget is a single read-only ``SELECT``. Its SQL (inline or from a saved query, resolved at refresh time)
  is checked when the widget is saved *and* every time it is refreshed, with the refreshing user's access
  level and the engine's normal guard (``query.check_allowed`` / ``trino_engine.check_trino``). A dashboard
  someone else wrote therefore never runs with more than the viewer's own rights, and a write statement is
  rejected even for engineers.
* Dashboard parameters are typed and bound as prepared-statement values (``$name`` in the SQL). They are
  never concatenated into SQL text.
* Results are cached per widget and parameter values for a TTL; ``refreshed_by``/``refreshed_role`` record
  who computed them. Every role reads the same tables, so they share the results. While a schema is restricted
  (ADR-0086) that is not so: viewers and analysts then get their own results, computed with the reader's rights.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import duckdb
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select

from . import metric_defs
from .config import get_settings
from .db import Dashboard, DashboardResult, DashboardWidget, SavedQuery, User, session_scope, utcnow
from .lakehouse.catalog import Access
from .lakehouse.query import SqlRejected, check_allowed, classify, named_parameters, query_service
from .lakehouse.trino_engine import TrinoFailure, check_trino, trino_parameters, trino_service
from .security import Principal, audit

log = logging.getLogger(__name__)

CHART_TYPES = ("table", "bar", "line", "area", "scatter", "map", "kpi")
AGGREGATIONS = ("none", "sum", "avg", "min", "max", "count")
PARAM_TYPES = ("string", "number", "integer", "date", "boolean")
PARAM_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
FIELD = re.compile(r"[^\x00-\x1f]{1,128}")
MAX_STRING_PARAM = 200
GRID_COLUMNS = 12

ChartType = Literal["table", "bar", "line", "area", "scatter", "map", "kpi"]
Aggregation = Literal["none", "sum", "avg", "min", "max", "count"]
ParamType = Literal["string", "number", "integer", "date", "boolean"]


class DashboardError(ValueError):
    """Invalid dashboard definition or parameter values (HTTP 422)."""


# ------------------------------------------------------------------ definitions


class ChartSpec(BaseModel):
    type: ChartType = "table"
    x: str | None = Field(None, max_length=128)
    y: list[str] = Field(default_factory=list, max_length=8)
    series: str | None = Field(None, max_length=128)
    aggregation: Aggregation = "none"
    stacked: bool = False
    places: Literal["countries", "us_states", "us_counties", "points"] | None = None  # for a map (ADR-0142, 0145, 0192)
    middle: float | None = Field(default=None, allow_inf_nan=False)  # where the two colours of a map meet, else zero

    @field_validator("x", "series")
    @classmethod
    def _field(cls, v: str | None) -> str | None:
        if v is not None and v != "" and not FIELD.fullmatch(v):
            raise ValueError("field names are 1-128 printable characters")
        return v or None

    @field_validator("y")
    @classmethod
    def _fields(cls, v: list[str]) -> list[str]:
        for f in v:
            if not FIELD.fullmatch(f):
                raise ValueError("field names are 1-128 printable characters")
        return v

    @model_validator(mode="after")
    def _shape(self) -> ChartSpec:
        if self.type in ("bar", "line", "area", "scatter") and (not self.x or not self.y):
            raise ValueError(f"a {self.type} chart needs an x field and at least one y field")
        if self.type == "map" and (not self.x or len(self.y) != 1):
            raise ValueError("a map needs an x field with countries or US states (codes or names) and one y field")
        if self.type == "kpi" and not self.y:
            raise ValueError("a kpi needs a value field (y)")
        return self


class Position(BaseModel):
    x: int = Field(0, ge=0, lt=GRID_COLUMNS)
    y: int = Field(0, ge=0, le=1000)
    w: int = Field(6, ge=1, le=GRID_COLUMNS)
    h: int = Field(4, ge=1, le=12)

    @model_validator(mode="after")
    def _fits(self) -> Position:
        if self.x + self.w > GRID_COLUMNS:
            raise ValueError(f"x + w must not exceed {GRID_COLUMNS}")
        return self


class ParamDef(BaseModel):
    name: str
    type: ParamType = "string"
    label: str = Field("", max_length=128)
    default: Any = None
    options: list[str | int | float] | None = Field(None, max_length=200)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not PARAM_NAME.fullmatch(v):
            raise ValueError("parameter names match [a-z][a-z0-9_]{0,31}")
        return v

    @model_validator(mode="after")
    def _default(self) -> ParamDef:
        if self.default is not None:
            self.default = coerce(self, self.default)
        return self


def coerce(defn: ParamDef, value: Any) -> Any:
    """Validate and convert one parameter value to its declared type (raises DashboardError)."""
    if value is None:
        return None
    t = defn.type
    try:
        if t == "string":
            if not isinstance(value, (str, int, float)) or isinstance(value, bool):
                raise ValueError("expected a string")
            v: Any = str(value)
            if len(v) > MAX_STRING_PARAM or any(ord(c) < 32 for c in v):
                raise ValueError(f"at most {MAX_STRING_PARAM} printable characters")
        elif t == "integer":
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                raise ValueError("expected an integer")
            v = int(value)
            if abs(v) > 2**63 - 1:
                raise ValueError("out of range")
        elif t == "number":
            if isinstance(value, bool):
                raise ValueError("expected a number")
            v = float(value)
            if not math.isfinite(v):
                raise ValueError("expected a finite number")
        elif t == "date":
            v = value if isinstance(value, date) else date.fromisoformat(str(value))
        else:  # boolean
            if isinstance(value, bool):
                v = value
            elif str(value).lower() in ("true", "1"):
                v = True
            elif str(value).lower() in ("false", "0"):
                v = False
            else:
                raise ValueError("expected true or false")
    except (TypeError, ValueError) as e:
        raise DashboardError(f"parameter {defn.name}: {e}") from None
    if defn.options and v not in [coerce_option(defn, o) for o in defn.options]:
        raise DashboardError(f"parameter {defn.name}: value is not one of the allowed options")
    return v


def coerce_option(defn: ParamDef, o: Any) -> Any:
    return coerce(ParamDef.model_construct(name=defn.name, type=defn.type, options=None), o)


def parse_params(defs: list[dict[str, Any]] | list[ParamDef]) -> list[ParamDef]:
    out = [d if isinstance(d, ParamDef) else ParamDef.model_validate(d) for d in defs]
    names = [d.name for d in out]
    if len(set(names)) != len(names):
        raise DashboardError("parameter names must be unique")
    return out


def resolve_params(defs: list[ParamDef], given: dict[str, Any] | None) -> dict[str, Any]:
    """Declared parameters with the given values (or defaults), typed. Unknown names are rejected."""
    given = dict(given or {})
    known = {d.name for d in defs}
    unknown = sorted(set(given) - known)
    if unknown:
        raise DashboardError(f"unknown parameters: {unknown}")
    return {d.name: coerce(d, given[d.name]) if d.name in given else d.default for d in defs}


def params_key(values: dict[str, Any], readers: bool = False) -> str:
    canon = json.dumps({k: _jsonish(v) for k, v in sorted(values.items())}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((canon + ("|readers" if readers else "")).encode()).hexdigest()


def own_results(p: Principal) -> bool:
    """Whether ``p`` must not get results that were computed with an engineer's rights (ADR-0086)."""
    from .lakehouse import restricted

    return not p.has_role("engineer") and bool(restricted.names())


def _jsonish(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (date, datetime)) else v


# ------------------------------------------------------------------ SQL checks


def referenced_params(sql: str, engine: str) -> set[str]:
    return trino_parameters(sql) if engine == "trino" else named_parameters(sql)


def check_widget_sql(sql: str, engine: str, access: Access, param_names: set[str]) -> None:
    """A widget must be one read-only SELECT that passes the engine guard for ``access`` and only uses
    declared parameters. Raises :class:`SqlRejected`."""
    if engine == "trino":
        stype, _ = check_trino(sql, access)
    else:
        types = classify(sql)
        if len(types) != 1:
            raise SqlRejected("Submit one statement at a time")
        stype = "select" if types[0] == duckdb.StatementType.SELECT else types[0].name.lower()
        if stype == "select":
            check_allowed(sql, access)
    if stype != "select":
        raise SqlRejected(f"Dashboard widgets must be read-only SELECT queries ({stype.upper()} is not allowed)")
    unknown = sorted(referenced_params(sql, engine) - param_names)
    if unknown:
        raise SqlRejected(f"Unknown dashboard parameters: {', '.join('$' + u for u in unknown)}")


def widget_sql(w: DashboardWidget, db: Any) -> str:
    if w.metric:
        q = metric_defs.WidgetMetric.model_validate(w.metric)
        try:
            row = metric_defs.by_name(db, q.name)
            names = {p["name"] for p in w.dashboard.parameters} if w.dashboard else set()
            return metric_defs.compile_query(metric_defs.definition(row), q, names)
        except (LookupError, metric_defs.MetricError) as e:
            raise SqlRejected(str(e)) from None
    if w.sql:
        return w.sql
    if w.saved_query_id:
        sq = db.get(SavedQuery, w.saved_query_id)
        if sq is None:
            raise SqlRejected("The saved query behind this widget was deleted")
        return sq.sql
    raise SqlRejected("Widget has no SQL")


# ------------------------------------------------------------------ refresh


@dataclass
class WidgetResult:
    widget_id: str
    status: str  # ok | error | rejected
    columns: list[dict[str, str]]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    error: str | None
    elapsed_ms: int | None
    refreshed_at: datetime
    refreshed_by: str
    refreshed_role: str
    cached: bool
    expires_at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "widget_id": self.widget_id,
            "status": self.status,
            "columns": self.columns,
            "rows": self.rows,
            "row_count": self.row_count,
            "truncated": self.truncated,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
            "refreshed_at": self.refreshed_at,
            "refreshed_by": self.refreshed_by,
            "refreshed_role": self.refreshed_role,
            "cached": self.cached,
            "expires_at": self.expires_at,
        }


def _as_utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _from_row(r: DashboardResult, cached: bool) -> WidgetResult:
    return WidgetResult(
        widget_id=r.widget_id,
        status=r.status,
        columns=r.columns,
        rows=r.rows,
        row_count=r.row_count,
        truncated=r.truncated,
        error=r.error,
        elapsed_ms=r.elapsed_ms,
        refreshed_at=_as_utc(r.refreshed_at),
        refreshed_by=r.refreshed_by,
        refreshed_role=r.refreshed_role,
        cached=cached,
        expires_at=_as_utc(r.expires_at),
    )


def cached_results(dashboard: Dashboard, values: dict[str, Any], db: Any, p: Principal) -> dict[str, dict[str, Any]]:
    """Latest stored result of every widget for these parameter values (also when expired; see ``expires_at``)."""
    key = params_key(values, own_results(p))
    ids = [w.id for w in dashboard.widgets]
    if not ids:
        return {}
    rows = db.scalars(
        select(DashboardResult).where(DashboardResult.widget_id.in_(ids), DashboardResult.params_key == key)
    ).all()
    return {r.widget_id: _from_row(r, cached=True).as_dict() for r in rows}


def _execute(sql: str, engine: str, access: Access, values: dict[str, Any], user: str):
    names = referenced_params(sql, engine)
    bound = {k: v for k, v in values.items() if k in names}
    limit = get_settings().dashboard_max_rows
    if engine == "trino":
        if not trino_service().configured():
            raise SqlRejected("Engine 'trino' is not available in this deployment (full profile only)")
        return trino_service().execute(sql, access, limit, None, None, user, params=bound)
    return query_service().execute(sql, access, limit, params=bound or None)


def refresh(
    dashboard_id: str,
    p: Principal,
    access: Access,
    values: dict[str, Any],
    force: bool = False,
    widget_ids: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Run (or reuse cached results of) the dashboard's widgets as ``p``. Returns ``{widget_id: result}``."""
    from .lakehouse import restricted

    now = utcnow()
    key = params_key(values, own_results(p))
    out: dict[str, dict[str, Any]] = {}
    with session_scope() as db:
        d = db.get(Dashboard, dashboard_id)
        if d is None:
            raise KeyError(dashboard_id)
        names = {pd.name for pd in parse_params(d.parameters)}
        ttl = d.cache_ttl_s if d.cache_ttl_s is not None else get_settings().dashboard_cache_ttl_s
        widgets = [w for w in d.widgets if widget_ids is None or w.id in widget_ids]
        errors = 0
        for w in widgets:
            existing = db.scalar(
                select(DashboardResult).where(DashboardResult.widget_id == w.id, DashboardResult.params_key == key)
            )
            if not force and existing is not None and existing.status == "ok" and _as_utc(existing.expires_at) > now:
                out[w.id] = _from_row(existing, cached=True).as_dict()
                continue
            status, err, res = "ok", None, None
            try:
                sql = widget_sql(w, db)
                check_widget_sql(sql, w.engine, access, names)
                res = _execute(sql, w.engine, access, values, p.username)
            except SqlRejected as e:
                status, err = "rejected", str(e)
                audit("dashboard.refresh", "denied", p.username, f"dashboard {d.id} widget {w.id}", err[:500])
            except TimeoutError as e:
                status, err = "error", str(e)
            except TrinoFailure as e:
                status, err = ("rejected" if e.denied else "error"), str(e)[:2000]
                if e.denied:
                    audit("dashboard.refresh", "denied", p.username, f"dashboard {d.id} widget {w.id}", err[:500])
            except duckdb.Error as e:
                status, err = "error", str(e).split("\n\nLINE")[0][:2000]
                if "Forbidden" in err or "not authorized" in err.lower():
                    status = "rejected"
                    audit("dashboard.refresh", "denied", p.username, f"dashboard {d.id} widget {w.id}", err[:500])
                    err = restricted.why_denied(sql) or err
            if status != "ok":
                errors += 1
            row = existing or DashboardResult(widget_id=w.id, params_key=key)
            row.params = {k: _jsonish(v) for k, v in values.items()}
            row.status, row.error = status, err
            row.columns = res.columns if res else []
            row.rows = res.rows if res else []
            row.row_count = res.row_count if res else 0
            row.truncated = bool(res.truncated) if res else False
            row.elapsed_ms = res.elapsed_ms if res else None
            row.refreshed_at, row.refreshed_by, row.refreshed_role = now, p.username, p.role
            row.expires_at = now + timedelta(seconds=max(0, ttl))
            if existing is None:
                db.add(row)
            db.flush()
            out[w.id] = _from_row(row, cached=False).as_dict()
        d.last_refreshed_at = now
        if not own_results(p):  # being refused a restricted schema is no failure of the dashboard
            d.last_refresh_error = f"{errors} widget(s) failed" if errors else None
        db.commit()
    if p.has_role("engineer") and restricted.names():
        # Viewers cannot refresh, so compute what they may see as well (ADR-0086).
        refresh(dashboard_id, replace(p, role="analyst"), "read", values, force, widget_ids)
    return out


# ------------------------------------------------------------------ scheduled refresh (lite scheduler)

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="olh-dash")
_inflight: set[str] = set()
_lock = threading.Lock()


def _owner_principal(username: str) -> Principal | None:
    with session_scope() as db:
        u = db.scalar(select(User).where(User.username == username))
        if u is None or u.disabled:
            return None
        return Principal(id=u.id, username=u.username, role=u.role)


def _scheduled_refresh(dashboard_id: str) -> None:
    from .lakehouse.catalog import access_for
    from .security import ROLE_RANK

    try:
        with session_scope() as db:
            d = db.get(Dashboard, dashboard_id)
            if d is None:
                return
            owner, defs = d.created_by, parse_params(d.parameters)
        p = _owner_principal(owner)
        if p is None or ROLE_RANK[p.role] < ROLE_RANK["analyst"]:
            with session_scope() as db:
                d = db.get(Dashboard, dashboard_id)
                if d is not None:
                    d.last_refresh_error = f"scheduled refresh skipped: owner {owner!r} is disabled or below analyst"
                    db.commit()
            return
        # Scheduled refreshes run as the dashboard's owner, never with more than the owner's current role.
        refresh(dashboard_id, p, access_for(p), resolve_params(defs, {}), force=True)
    except Exception as e:  # noqa: BLE001 — a bad dashboard must not break the scheduler
        log.exception("scheduled refresh of dashboard %s failed", dashboard_id)
        with session_scope() as db:
            d = db.get(Dashboard, dashboard_id)
            if d is not None:
                d.last_refresh_error = f"scheduled refresh failed: {e}"[:2000]
                db.commit()
    finally:
        with _lock:
            _inflight.discard(dashboard_id)


def fire_due_refreshes(now: datetime | None = None) -> list[str]:
    """Called by the scheduler tick: queue a refresh of every dashboard whose ``next_refresh_at`` passed and
    compute its next fire time. Returns the ids queued."""
    from .pipelines.cron import Cron

    now = now or utcnow()
    queued: list[str] = []
    with session_scope() as db:
        due = db.scalars(
            select(Dashboard).where(Dashboard.refresh_cron.is_not(None), Dashboard.next_refresh_at <= now)
        ).all()
        for d in due:
            try:
                d.next_refresh_at = Cron.parse(d.refresh_cron or "").next_after(now, d.refresh_timezone)
            except Exception as e:  # noqa: BLE001 — invalid cron stored before validation existed
                d.next_refresh_at, d.last_refresh_error = None, f"invalid refresh cron: {e}"
                continue
            with _lock:
                if d.id in _inflight:
                    continue
                _inflight.add(d.id)
            queued.append(d.id)
        db.commit()
    for i in queued:
        _pool.submit(_scheduled_refresh, i)
    return queued


# ------------------------------------------------------------------ templates

_MARKETS_FILTER = "trade_date BETWEEN $start_date AND $end_date AND ($symbol = '' OR symbol = $symbol)"
_MOST_TRADED = "'EURUSD', 'EURJPY', 'EURGBP', 'EURCNY', 'EURCHF', 'EURAUD', 'EURCAD', 'EURHKD'"  # one colour each
_FEATURES = "lakehouse.gld_markets.fct_daily_features"

_WEATHER = (
    "FROM lakehouse.gld_weather.fct_daily_weather w JOIN lakehouse.gld_weather.dim_location l USING (location_id) "
    "WHERE w.observed_on BETWEEN $start_date AND $end_date AND ($region = '' OR l.region = $region)"
)

_EVENTS = (
    "FROM lakehouse.gld_filings.fct_company_event e JOIN lakehouse.gld_filings.dim_event d USING (item_code) "
    "JOIN lakehouse.gld_filings.dim_company c USING (company_id)"
)
_FILINGS = (
    "FROM lakehouse.gld_filings.fct_company_year f JOIN lakehouse.gld_filings.dim_company c USING (company_id) "
    "WHERE f.calendar_year = $year AND ($state = '' OR c.state_code = $state)"
)

_CRYPTO = (
    "FROM lakehouse.gld_crypto.fct_coin_day WHERE trade_date BETWEEN $start_date AND $end_date "
    "AND ($coin = '' OR coin = $coin)"
)

_CONTRACT_YEAR = "(SELECT max(fiscal_year) FROM lakehouse.gld_contracts.fct_agency_year WHERE is_complete)"

_CONTRACT_PLACES = (
    "FROM lakehouse.gld_contracts.fct_place_year f JOIN lakehouse.gld_contracts.dim_place d USING (place_code) "
    f"WHERE f.fiscal_year = {_CONTRACT_YEAR}"
)

_HOLDERS_NOW = "(SELECT max(period_end) FROM lakehouse.gld_holders.fct_manager_quarter)"
_HOLDER = (
    "FROM lakehouse.gld_holders.fct_holding f JOIN lakehouse.gld_holders.dim_manager m USING (manager_id) "
    "JOIN lakehouse.gld_holders.dim_security s USING (security_id) "
    f"WHERE m.name ILIKE '%' || $investor || '%' AND f.position = 'Shares' AND f.period_end = {_HOLDERS_NOW}"
)
_HELD = (
    "FROM lakehouse.gld_holders.fct_security_quarter f JOIN lakehouse.gld_holders.dim_security s USING (security_id) "
    f"WHERE f.period_end = {_HOLDERS_NOW}"
)

_INSIDERS = "lakehouse.gld_insiders"
_INSIDER_MONTH = f"(SELECT max(month_end) FROM {_INSIDERS}.fct_market_month)"
_INSIDERS_NOW = (
    f"FROM {_INSIDERS}.fct_market_month WHERE who = 'Directors and officers' AND month_end = {_INSIDER_MONTH}"
)
_INSIDER_TRADES = (
    f"FROM {_INSIDERS}.fct_trade WHERE role IN ('Officer', 'Director') AND NOT is_repeat "
    f"AND trade_date > {_INSIDER_MONTH} - INTERVAL 3 MONTH"
)
_OFFERINGS = "lakehouse.gld_offerings"
_OFFERING_MONTH = f"(SELECT max(month_end) FROM {_OFFERINGS}.fct_month)"
_OFFERINGS_NOW = f"FROM {_OFFERINGS}.fct_month WHERE month_end = {_OFFERING_MONTH}"
_OFFERING_YEAR = f"month_end > {_OFFERING_MONTH} - INTERVAL 12 MONTH"
_OFFERING_NOTICES = (
    f"FROM {_OFFERINGS}.fct_notice WHERE NOT is_repeat AND NOT is_merger "
    f"AND filed_on > {_OFFERING_MONTH} - INTERVAL 3 MONTH"
)
_TRADED_MONTH = "(SELECT max(month_end) FROM lakehouse.gld_trading.fct_security_month)"
_TRADED = (
    "FROM lakehouse.gld_trading.fct_security_month f JOIN lakehouse.gld_trading.dim_security s USING (ticker) "
    f"WHERE f.month_end = {_TRADED_MONTH}"
)
_GRANT_YEAR = "(SELECT max(fiscal_year) FROM lakehouse.gld_grants.fct_agency_year WHERE is_complete)"
_GRANT_PLACES = (
    "FROM lakehouse.gld_grants.fct_place_year f JOIN lakehouse.gld_grants.dim_place d USING (place_code) "
    f"WHERE f.fiscal_year = {_GRANT_YEAR}"
)
_COMPLAINTS_NOW = "(SELECT max(quarter_end) FROM lakehouse.gld_complaints.fct_product_quarter)"
_COMPLAINTS_YEAR = f"quarter_end > {_COMPLAINTS_NOW} - INTERVAL 1 YEAR"
_FUNDS_NOW = "(SELECT max(quarter_end) FROM lakehouse.gld_funding.fct_strategy_quarter)"
_ALL_FUNDS = (
    f"FROM lakehouse.gld_funding.fct_strategy_quarter WHERE strategy_key = 'all' AND quarter_end = {_FUNDS_NOW}"
)
_YEAR_OF_PEOPLE = "(SELECT max(year) FROM lakehouse.gld_us_counties.fct_state_year WHERE moved_within_usa IS NOT NULL)"
_YEAR_OF_INCOME = "(SELECT max(year) FROM lakehouse.gld_us_counties.fct_state_year WHERE income_usd IS NOT NULL)"
_STATES_PEOPLE = f"FROM lakehouse.gld_us_counties.fct_state_year WHERE year = {_YEAR_OF_PEOPLE}"
_STATES_INCOME = f"FROM lakehouse.gld_us_counties.fct_state_year WHERE year = {_YEAR_OF_INCOME}"
_COUNTIES_PEOPLE = (
    "FROM lakehouse.gld_us_counties.fct_county_year y "
    "JOIN lakehouse.gld_us_counties.dim_county d USING (county_code) "
    f"WHERE y.year = {_YEAR_OF_PEOPLE} AND y.moved_within_usa IS NOT NULL"
)
_MONEY_USA = (
    "FROM lakehouse.gld_currencies.fct_country_month WHERE country_code = 'USA' "
    "AND effective_index IS NOT NULL ORDER BY month DESC LIMIT 1"
)
# Some countries report late. The month before the newest one has nearly all currencies.
_MONEY_NOW = (
    "FROM lakehouse.gld_currencies.fct_currency_month r JOIN lakehouse.gld_currencies.dim_currency d "
    "USING (currency_code) JOIN lakehouse.gld_currencies.dim_country c USING (currency_code) "
    "WHERE NOT c.is_group AND r.month = (SELECT max(month) - INTERVAL 1 MONTH "
    "FROM lakehouse.gld_currencies.fct_currency_month)"
)
_CREDIT_ALL = (
    "FROM lakehouse.gld_credit.fct_country_quarter WHERE country_code = 'ALL' AND total_usd_bn IS NOT NULL "
    "ORDER BY quarter_end DESC LIMIT 1"
)
_CREDIT_NOW = (
    "FROM lakehouse.gld_credit.fct_country_quarter f JOIN lakehouse.gld_credit.dim_country d USING (country_code) "
    "WHERE NOT d.is_group AND f.quarter_end = (SELECT max(quarter_end) FROM lakehouse.gld_credit.fct_country_quarter)"
)
_CREDIT_AVERAGE = (
    " JOIN (SELECT country_code, avg(private_service_pct) AS average "
    "FROM lakehouse.gld_credit.fct_country_quarter GROUP BY 1) a USING (country_code) WHERE"
)
_NATIONS = "lakehouse.gld_country_profiles"
# Mean percentile of the figures where most people would agree what is better, for countries that have most of them
_NATIONS_GOOD = (
    "WITH good AS (SELECT f.country_code, count(*) AS figures, "
    "avg(CASE d.better WHEN 'high' THEN f.percentile ELSE 100 - f.percentile END) AS score "
    f"FROM {_NATIONS}.fct_country_figure f JOIN {_NATIONS}.dim_figure d USING (figure) WHERE d.better IS NOT NULL "
    f"GROUP BY 1 HAVING count(*) >= 0.7 * (SELECT count(*) FROM {_NATIONS}.dim_figure WHERE better IS NOT NULL))"
)
_PLACES = "lakehouse.gld_places"
# Mean percentile of the figures where most people would agree what is better, for counties that have most of them
_PLACES_GOOD = (
    "WITH good AS (SELECT f.county_code, count(*) AS figures, "  # noqa: S608
    "avg(CASE d.better WHEN 'high' THEN f.percentile ELSE 100 - f.percentile END) AS score "
    f"FROM {_PLACES}.fct_county_figure f JOIN {_PLACES}.dim_figure d USING (figure) WHERE d.better IS NOT NULL "
    f"GROUP BY 1 HAVING count(*) >= (SELECT 0.7 * count(better) FROM {_PLACES}.dim_figure))"
)
_STATES = "lakehouse.gld_state_profiles"
# Mean percentile of the figures where most people would agree what is better
_STATES_GOOD = (
    "WITH good AS (SELECT f.state_code, f.state, count(*) AS figures, "
    "avg(CASE d.better WHEN 'high' THEN f.percentile ELSE 100 - f.percentile END) AS score "
    f"FROM {_STATES}.fct_state_figure f JOIN {_STATES}.dim_figure d USING (figure) WHERE d.better IS NOT NULL "
    "GROUP BY ALL)"
)
_PLANET = "lakehouse.gld_planet"
_PEOPLE = "lakehouse.gld_population"
_SPACE = "lakehouse.gld_space"
_WEALTH = "lakehouse.gld_wealth"
_BORDERS = "lakehouse.gld_borders"
_HURRICANES = "lakehouse.gld_hurricanes"
_FOODS = "lakehouse.gld_foods"
_CASH = "lakehouse.gld_government_cash"
_WORK = "lakehouse.gld_occupations"
_MORTGAGES = "lakehouse.gld_mortgages"
_STRESS = "lakehouse.gld_funding.fct_market_stress"
_PLANETS = "lakehouse.gld_space.fct_exoplanet"
_AI = "lakehouse.gld_ai"
_CLIMATE = "lakehouse.gld_climate"
_NONPROFITS = "lakehouse.gld_nonprofits"
_FOOTBALL = "lakehouse.gld_football"
_CONFLICTS = "lakehouse.gld_conflicts"
_LAST_FULL_YEAR = f"(SELECT max(year) FROM {_CONFLICTS}.fct_country_year WHERE NOT is_preliminary)"
_REFUGEES = "lakehouse.gld_refugees"
_MEDICINES = "lakehouse.gld_medicines"
_LIVING = "lakehouse.gld_households"
_LIVING_NOW = f"year = (SELECT max(year) FROM {_LIVING}.fct_usa_year)"  # noqa: S608
_REFUGEES_YEAR = f"(SELECT max(year) FROM {_REFUGEES}.fct_country_year)"  # noqa: S608
_REFUGEES_FULL = f"(SELECT max(year) FROM {_REFUGEES}.fct_country_year WHERE is_complete)"  # noqa: S608
_HOMES = "lakehouse.gld_homes"
_JOBS = "lakehouse.gld_business"
_JOBS_YEAR = f"(SELECT max(year) FROM {_JOBS}.fct_usa_year)"  # noqa: S608
_FLAWS = "lakehouse.gld_vulnerabilities"
_REGULATIONS = "lakehouse.gld_regulations"
_HEALTH = "lakehouse.gld_health"
_PROFILES = "lakehouse.gld_companies"
# Mean percentile of the figures where most people would agree what is better, for companies that have most of them
_PROFILES_GOOD = (
    "WITH good AS (SELECT f.company_id, count(*) AS figures, "  # noqa: S608
    "avg(CASE d.better WHEN 'high' THEN f.percentile ELSE 100 - f.percentile END) AS score "
    f"FROM {_PROFILES}.fct_company_figure f JOIN {_PROFILES}.dim_figure d USING (figure) WHERE d.better IS NOT NULL "
    f"GROUP BY 1 HAVING count(*) >= (SELECT 0.6 * count(better) FROM {_PROFILES}.dim_figure))"
)
_COLLEGES = "lakehouse.gld_colleges"
_COLLEGES_NOW = f"year = (SELECT max(year) FROM {_COLLEGES}.fct_usa_year)"  # noqa: S608
_MOVES = "lakehouse.gld_moves"
_MOVES_NOW = f"year = (SELECT max(year) FROM {_MOVES}.fct_state_year)"  # noqa: S608
_AIR = "lakehouse.gld_air"
_AIR_NOW = f"year = (SELECT max(year) FROM {_AIR}.fct_trend)"  # noqa: S608
_AIR_CHANGE = (
    "SELECT format('{{:+.0f}} % since {{}}', change_pct, since) AS change "  # noqa: S608
    f"FROM {_AIR}.fct_trend WHERE pollutant = '{{}}' ORDER BY since, year DESC LIMIT 1"
)
_ROADS = "lakehouse.gld_roads"
_ROADS_NOW = f"year = (SELECT max(year) FROM {_ROADS}.fct_year)"  # noqa: S608
_VOTE = "lakehouse.gld_elections"
_VOTE_NOW = f"cycle = (SELECT max(cycle) FROM {_VOTE}.fct_cycle WHERE is_over)"  # noqa: S608
_CARE = "lakehouse.gld_medicare"
_CARE_NOW = f"FROM {_CARE}.fct_year WHERE age_group = 'All' AND year = (SELECT max(year) FROM {_CARE}.fct_year)"  # noqa: S608
_LOANS = "lakehouse.gld_loans"
_LOANS_NOW = f"FROM {_LOANS}.fct_year WHERE fiscal_year = (SELECT max(fiscal_year) FROM {_LOANS}.fct_year)"  # noqa: S608
_LOANS_FAILED = "round(100.0 * sum(f.charged_off) / nullif(sum(f.paid_out), 0), 1) AS failed_pct"
_FLIGHTS_NOW = (
    "FROM lakehouse.gld_flights.{} f WHERE f.month = (SELECT max(month) FROM lakehouse.gld_flights.fct_month)"
)
_FLIGHTS_AIRLINE = _FLIGHTS_NOW.format("fct_airline_month").replace(
    " WHERE", " JOIN lakehouse.gld_flights.dim_airline d USING (airline_code) WHERE", 1
)
_FLIGHTS_AIRPORT = _FLIGHTS_NOW.format("fct_airport_month").replace(
    " WHERE", " JOIN lakehouse.gld_flights.dim_airport d USING (airport_code) WHERE", 1
)
_EMISSIONS_YEAR = (
    "(SELECT max(year) FROM lakehouse.gld_emissions.fct_area_year WHERE area_code = 'WORLD' AND co2_tonnes IS NOT NULL)"
)
_EMISSIONS_YEAR_OF_GASES = (
    "(SELECT max(year) FROM lakehouse.gld_emissions.fct_area_year WHERE area_code = 'WORLD' "
    "AND warming_celsius IS NOT NULL AND consumption_tonnes IS NOT NULL)"
)
_EMISSIONS_WORLD = f"FROM lakehouse.gld_emissions.fct_area_year WHERE area_code = 'WORLD' AND year = {_EMISSIONS_YEAR}"
_EMISSIONS_COUNTRIES = (
    "FROM lakehouse.gld_emissions.fct_area_year y JOIN lakehouse.gld_emissions.dim_area a USING (area_code) "
    "WHERE a.kind = 'country'"
)
_HAZARDS_NOW = (
    "FROM lakehouse.gld_hazards.fct_twelve_months WHERE tornadoes_12m IS NOT NULL ORDER BY month_end DESC LIMIT 1"
)
_STORMS_UNTIL = "(SELECT max(month_end) FROM lakehouse.gld_hazards.fct_storm_month)"
_TEN_YEARS_OF_STORMS = (
    f"FROM lakehouse.gld_hazards.fct_storm_month WHERE month_end > {_STORMS_UNTIL} - INTERVAL 10 YEAR"
)
_ECONOMY_NOW = (
    "FROM lakehouse.gld_economies.fct_newest n JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
    "WHERE n.indicator ="
)
_WORLD = (
    "FROM lakehouse.gld_economies.fct_outlook_year WHERE economy_code = 'W' AND year >= year(current_date) "
    "AND gdp_growth_pct IS NOT NULL"
)
_NEXT_YEAR = "least(year(current_date) + 1, (SELECT max(year) FROM lakehouse.gld_economies.fct_outlook_year))"
_CRYPTO_NOW = (
    "FROM lakehouse.gld_crypto.fct_coin_snapshot WHERE snapshot_date = (SELECT max(snapshot_date) "
    "FROM lakehouse.gld_crypto.fct_coin_snapshot) AND ($coin = '' OR coin = $coin)"
)

_POSITIONS = (
    "FROM lakehouse.gld_positions.fct_market_report f JOIN lakehouse.gld_positions.dim_market m USING (market_code) "
    "WHERE f.report_date BETWEEN $start_date AND $end_date AND ($commodity_group = '' "
    "OR m.commodity_group = $commodity_group)"
)
_NEWEST = f"{_POSITIONS} AND f.report_date = m.last_report AND m.in_newest_report"

_COMMODITIES = (
    "FROM lakehouse.gld_commodities.fct_commodity_month f JOIN lakehouse.gld_commodities.dim_commodity c "
    "USING (commodity) WHERE f.month BETWEEN $start_date AND $end_date AND ($commodity_group = '' "
    "OR c.commodity_group = $commodity_group)"
)

_COUNTRIES = (
    "FROM lakehouse.gld_countries.fct_country_year JOIN lakehouse.gld_countries.dim_country USING (country_code) "
    "WHERE NOT is_group AND year = $year"
)
# Three sources on the keys that they share (ADR-0134): a harvest, who lives there, and what the world pays for it.
_FOOD = (
    "FROM lakehouse.gld_agriculture.fct_product_country_year f "
    "JOIN lakehouse.gld_agriculture.dim_product p USING (product_code) "
    "JOIN lakehouse.gld_agriculture.dim_country c USING (country_code) "
    "JOIN (SELECT country_code AS iso3, arg_max(population, year) AS people "
    "FROM lakehouse.gld_countries.fct_country_year WHERE population > 0 GROUP BY 1) w ON w.iso3 = c.iso3 "
    "WHERE p.product_name = $product AND f.market_year = $year"
)
_POWER = (
    "FROM lakehouse.gld_electricity.fct_country_year f "
    "JOIN lakehouse.gld_electricity.dim_country c USING (country_code) WHERE c.country_name = $country"
)
_CURVE = (
    "FROM lakehouse.gld_yields.fct_curve_day WHERE rate_date > "
    "(SELECT max(rate_date) FROM lakehouse.gld_yields.fct_curve_day) - $days"
)
_BUDGET = (
    "FROM lakehouse.gld_budget.fct_budget_month f JOIN lakehouse.gld_budget.dim_budget_line d USING (line_key) "
    "WHERE f.month_end = (SELECT max(month_end) FROM lakehouse.gld_budget.fct_budget_month)"
)
_DEBT = (
    "FROM lakehouse.gld_debt.fct_security_month f JOIN lakehouse.gld_debt.dim_security d USING (security_key) "
    "WHERE year(f.month_end) >= $from_year"
)
_EUROPE = "FROM lakehouse.gld_europe.fct_country_month f JOIN lakehouse.gld_europe.dim_country c USING (country_code) "
_FARM = (
    "FROM lakehouse.gld_agriculture.fct_product_country_year f "
    "JOIN lakehouse.gld_agriculture.dim_product p USING (product_code) "
    "JOIN lakehouse.gld_agriculture.dim_country c USING (country_code) WHERE p.product_name = $product"
)
_BANK = (
    "FROM lakehouse.gld_central_banks.fct_country_month f "
    "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) WHERE c.country_name = $country"
)
_HOLDERS = (
    "FROM lakehouse.gld_foreign_holdings.fct_country_month f "
    "JOIN lakehouse.gld_foreign_holdings.dim_country d USING (country_code)"
)
_LAST_HOLDINGS = "f.month_end = (SELECT max(month_end) FROM lakehouse.gld_foreign_holdings.fct_country_month)"
_HOUSES = (
    "FROM lakehouse.gld_house_prices.fct_place_quarter f JOIN lakehouse.gld_house_prices.dim_place d USING (place_code)"
)
_LAST_PRICES = "f.quarter_end = (SELECT max(quarter_end) FROM lakehouse.gld_house_prices.fct_place_quarter)"
_US_BANKS = "FROM lakehouse.gld_us_banks.fct_bank_quarter q JOIN lakehouse.gld_us_banks.dim_bank b USING (bank_id)"
_NEWEST_QUARTER = "q.quarter_end = (SELECT max(quarter_end) FROM lakehouse.gld_us_banks.fct_bank_quarter)"

TEMPLATES: dict[str, dict[str, Any]] = {
    "weather-overview": {
        "title": "Weather overview",
        "pipeline": "weather_medallion",
        "description": "Temperature and rain of US cities by region and place, from real NOAA measurements (needs the "
        "weather_medallion pipeline).",
        "parameters": [
            {"name": "start_date", "type": "date", "label": "From", "default": "2000-01-01"},
            {"name": "end_date", "type": "date", "label": "To", "default": "2099-12-31"},
            {"name": "region", "type": "string", "label": "Region (empty = all)", "default": ""},
        ],
        "widgets": [
            {
                "title": "Locations",
                "sql": f"SELECT count(DISTINCT location_id) AS locations {_WEATHER}",
                "chart": {"type": "kpi", "y": ["locations"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest day",
                "sql": f"SELECT CAST(max(w.observed_on) AS VARCHAR) AS newest_day {_WEATHER}",
                "chart": {"type": "kpi", "y": ["newest_day"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Average temperature (°C)",
                "sql": f"SELECT round(avg(w.tmean_c), 1) AS avg_c {_WEATHER}",
                "chart": {"type": "kpi", "y": ["avg_c"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Wet days (%)",
                "sql": f"SELECT round(100 * avg(CAST(w.is_wet_day AS INTEGER)), 1) AS wet_days_pct {_WEATHER}",
                "chart": {"type": "kpi", "y": ["wet_days_pct"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Temperature by region (°C, 7-day average)",
                "sql": f"SELECT w.observed_on, l.region, round(avg(w.tmean_7d_c), 1) AS temperature_c {_WEATHER} "
                "AND w.tmean_7d_c IS NOT NULL GROUP BY ALL ORDER BY 1, 2",
                "chart": {"type": "line", "x": "observed_on", "y": ["temperature_c"], "series": "region"},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Most rain and melted snow (mm)",
                "sql": "SELECT concat_ws(', ', l.city, l.state_code) AS place, "
                f"round(sum(w.precipitation_mm)) AS precipitation_mm {_WEATHER} "
                "GROUP BY l.location_id, l.city, l.state_code ORDER BY 2 DESC NULLS LAST LIMIT 12",
                "chart": {"type": "bar", "x": "place", "y": ["precipitation_mm"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Locations and their extremes",
                "sql": "SELECT l.city, l.state, l.elevation_m, max(w.tmax_c) AS hottest_c, min(w.tmin_c) AS coldest_c, "
                f"round(sum(w.heating_degree_days)) AS heating_degree_days {_WEATHER} "
                "GROUP BY l.location_id, l.city, l.state, l.elevation_m ORDER BY hottest_c DESC NULLS LAST",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Average temperature by place (°C)",
                "sql": "SELECT concat_ws(', ', l.city, l.state_code) AS place, l.latitude, l.longitude, "
                f"round(avg(w.tmean_c), 1) AS average_c {_WEATHER} GROUP BY ALL ORDER BY 1",
                "chart": {"type": "map", "places": "points", "x": "place", "y": ["average_c"]},
                "position": {"x": 0, "y": 12, "w": 12, "h": 7},
            },
        ],
    },
    "companies-overview": {
        "title": "Companies overview",
        "pipeline": "filings_medallion",
        "description": "Revenue, profit and growth of US listed companies by state and industry, from their filings "
        "with the SEC (needs the filings_medallion pipeline).",
        "parameters": [
            {"name": "year", "type": "integer", "label": "Year", "default": 2025},
            {"name": "state", "type": "string", "label": "State, two letters (empty = all)", "default": ""},
            {"name": "ticker", "type": "string", "label": "Company, ticker", "default": "AAPL"},
        ],
        "widgets": [
            {
                "title": "Companies",
                "sql": f"SELECT count(*) AS companies {_FILINGS}",
                "chart": {"type": "kpi", "y": ["companies"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Revenue (billion USD)",
                "sql": f"SELECT round(sum(f.revenue) / 1e9) AS revenue_bn {_FILINGS}",
                "chart": {"type": "kpi", "y": ["revenue_bn"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Companies with a profit (%)",
                "sql": "SELECT round(100 * avg(CASE WHEN f.net_income > 0 THEN 1.0 ELSE 0.0 END), 1) AS profitable_pct "
                f"{_FILINGS} AND f.net_income IS NOT NULL",
                "chart": {"type": "kpi", "y": ["profitable_pct"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Median revenue growth (%)",
                "sql": f"SELECT round(100 * median(f.revenue_growth), 1) AS growth_pct {_FILINGS}",
                "chart": {"type": "kpi", "y": ["growth_pct"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Revenue by state of the head office (billion USD)",
                "sql": f"SELECT c.state_code, round(sum(f.revenue) / 1e9) AS revenue_bn {_FILINGS} "
                "AND c.state_code IS NOT NULL GROUP BY 1 ORDER BY 2 DESC NULLS LAST",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["revenue_bn"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 5},
            },
            {
                "title": "Net margin by industry (%, large companies)",
                "sql": "SELECT c.industry, round(sum(f.revenue) / 1e9) AS revenue_bn, "
                "round(100 * sum(f.net_income) / sum(f.revenue), 1) AS net_margin_pct "
                f"{_FILINGS} AND c.industry IS NOT NULL AND f.revenue > 0 AND f.net_income IS NOT NULL "
                "GROUP BY 1 ORDER BY 2 DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 2, "w": 6, "h": 5},
            },
            {
                "title": "Largest companies",
                "sql": "SELECT c.name, c.ticker, c.city, c.state, round(f.revenue / 1e9, 1) AS revenue_bn, "
                "round(f.net_income / 1e9, 1) AS net_income_bn, round(100 * f.revenue_growth, 1) AS growth_pct, "
                f"f.year_ended_on {_FILINGS} ORDER BY f.revenue DESC NULLS LAST LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 7, "w": 12, "h": 6},
            },
            {
                "title": "Quarters of one company (billion USD)",
                "sql": "SELECT q.calendar_year || ' Q' || q.calendar_quarter AS quarter, "
                "round(q.revenue / 1e9, 1) AS revenue_bn, round(q.net_income / 1e9, 1) AS net_income_bn "
                "FROM lakehouse.gld_filings.fct_company_quarter q JOIN lakehouse.gld_filings.dim_company c "
                "USING (company_id) WHERE c.ticker = upper($ticker) ORDER BY 1",
                "chart": {"type": "bar", "x": "quarter", "y": ["revenue_bn", "net_income_bn"]},
                "position": {"x": 0, "y": 13, "w": 12, "h": 5},
            },
            {
                "title": "What the largest companies do with their money (billion USD)",
                "sql": "SELECT coalesce(c.ticker, c.name) AS company, "
                "round(f.capital_expenditure / 1e9, 1) AS investments, "
                "round(f.dividends_paid / 1e9, 1) AS dividends, round(f.share_buybacks / 1e9, 1) AS share_buybacks "
                f"{_FILINGS} AND f.operating_cash_flow IS NOT NULL AND f.capital_expenditure IS NOT NULL "
                "ORDER BY f.operating_cash_flow DESC LIMIT 12",
                "chart": {"type": "bar", "x": "company", "y": ["investments", "dividends", "share_buybacks"]},
                "position": {"x": 0, "y": 18, "w": 12, "h": 5},
            },
            {
                "title": "Bad news of the last twelve months",
                "sql": f"SELECT e.filed_on, c.name, d.event, c.industry, c.state {_EVENTS} WHERE d.is_warning "
                "AND NOT e.is_correction AND e.filed_on > current_date - INTERVAL 12 MONTH "
                "ORDER BY 1 DESC, 2, 3 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 23, "w": 6, "h": 6},
            },
            {
                "title": "What happened to one company",
                "sql": f"SELECT e.filed_on, d.event, d.kind, e.filing_url {_EVENTS} WHERE c.ticker = upper($ticker) "
                "AND d.kind <> 'Attachment' ORDER BY 1 DESC, 2 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 23, "w": 6, "h": 6},
            },
            {
                "title": "Large companies whose directors or top managers changed, by month",
                "sql": "SELECT last_day(e.filed_on) AS month_end, count(DISTINCT e.company_id) AS companies "
                f"{_EVENTS} WHERE e.item_code = '5.02' AND e.filed_on >= date_trunc('month', current_date) - "
                "INTERVAL 12 MONTH GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "month_end", "y": ["companies"]},
                "position": {"x": 0, "y": 29, "w": 12, "h": 5},
            },
        ],
    },
    "countries": {
        "title": "Countries of the world",
        "pipeline": "countries_medallion",
        "description": "Population, economy and health by country, from the World Bank "
        "(needs the countries_medallion pipeline).",
        "parameters": [
            {"name": "year", "type": "integer", "label": "Year", "default": 2024},
            {"name": "country", "type": "string", "label": "Country, such as India", "default": "India"},
        ],
        "widgets": [
            {
                "title": "People in the world (billion)",
                "sql": "SELECT round(population / 1e9, 2) AS billion FROM lakehouse.gld_countries.fct_country_year "
                "WHERE country_code = 'WLD' AND year = $year",
                "chart": {"type": "kpi", "y": ["billion"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Life expectancy in the world (years)",
                "sql": "SELECT round(life_expectancy_years, 1) AS years FROM lakehouse.gld_countries.fct_country_year "
                "WHERE country_code = 'WLD' AND year = $year",
                "chart": {"type": "kpi", "y": ["years"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Economy of the world (trillion US dollars)",
                "sql": "SELECT round(gdp_usd / 1e12, 1) AS trillion_usd FROM lakehouse.gld_countries.fct_country_year "
                "WHERE country_code = 'WLD' AND year = $year",
                "chart": {"type": "kpi", "y": ["trillion_usd"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Life expectancy (years)",
                "sql": f"SELECT country_code, country_name, round(life_expectancy_years, 1) AS years {_COUNTRIES} "
                "AND life_expectancy_years IS NOT NULL ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["years"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 6},
            },
            {
                "title": "Largest economies (trillion US dollars)",
                "sql": f"SELECT country_name, round(gdp_usd / 1e12, 2) AS trillion_usd {_COUNTRIES} "
                "AND gdp_usd IS NOT NULL ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country_name", "y": ["trillion_usd"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 5},
            },
            {
                "title": "Richer countries live longer (dollars per person, years)",
                "sql": "SELECT country_name, round(gdp_per_person_ppp) AS dollars_per_person, "
                f"round(life_expectancy_years, 1) AS life_expectancy {_COUNTRIES} "
                "AND gdp_per_person_ppp IS NOT NULL AND life_expectancy_years IS NOT NULL ORDER BY 2",
                "chart": {"type": "scatter", "x": "dollars_per_person", "y": ["life_expectancy"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 5},
            },
            {
                "title": "Growth and inflation of the country (% a year)",
                "sql": "SELECT year, round(gdp_growth_pct, 1) AS growth, round(inflation_pct, 1) AS inflation "
                "FROM lakehouse.gld_countries.fct_country_year JOIN lakehouse.gld_countries.dim_country "
                "USING (country_code) WHERE country_name = $country ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["growth", "inflation"]},
                "position": {"x": 0, "y": 13, "w": 6, "h": 5},
            },
            {
                "title": "People by region (million)",
                "sql": "SELECT region, round(sum(population) / 1e6) AS million "
                f"{_COUNTRIES} GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "region", "y": ["million"]},
                "position": {"x": 6, "y": 13, "w": 6, "h": 5},
            },
            {
                "title": "Countries",
                "sql": "SELECT country_name, region, income_group, round(population / 1e6, 1) AS people_million, "
                "round(gdp_per_person_usd) AS gdp_per_person, round(gdp_growth_pct, 1) AS growth_pct, "
                "round(inflation_pct, 1) AS inflation_pct, round(unemployment_pct, 1) AS unemployment_pct, "
                f"round(co2_tonnes_per_person, 1) AS co2_tonnes {_COUNTRIES} ORDER BY population DESC NULLS LAST",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 18, "w": 12, "h": 6},
            },
        ],
    },
    "interest-rates": {
        "title": "Interest rates",
        "pipeline": "yields_medallion",
        "description": "What government bonds pay in the US and the euro area, from the US Treasury and the European "
        "Central Bank (needs the yields_medallion pipeline).",
        "parameters": [
            {"name": "days", "type": "integer", "label": "Days", "default": 1100},
        ],
        "widgets": [
            {
                "title": "A US bond of 10 years pays (% a year)",
                "sql": "SELECT arg_max(rate_10y, rate_date) AS rate_10y FROM lakehouse.gld_yields.fct_curve_day",
                "chart": {"type": "kpi", "y": ["rate_10y"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "More than a bond of 2 years (basis points)",
                "sql": "SELECT arg_max(spread_10y_2y_bp, rate_date) AS spread_bp "
                "FROM lakehouse.gld_yields.fct_curve_day",
                "chart": {"type": "kpi", "y": ["spread_bp"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Inflation expected over 10 years (% a year)",
                "sql": "SELECT arg_max(expected_inflation_10y, rate_date) AS inflation_pct "
                "FROM lakehouse.gld_yields.fct_curve_day",
                "chart": {"type": "kpi", "y": ["inflation_pct"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "US rates (% a year)",
                "sql": f"SELECT rate_date, rate_3m, rate_2y, rate_10y, rate_30y {_CURVE} ORDER BY 1",
                "chart": {"type": "line", "x": "rate_date", "y": ["rate_3m", "rate_2y", "rate_10y", "rate_30y"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "The US curve now and a year ago (% a year)",
                "sql": "SELECT d.maturity, f.rate_pct AS now, round(f.rate_pct - f.change_1y_bp / 100, 2) AS year_ago "
                "FROM lakehouse.gld_yields.fct_rate_day f "
                "JOIN lakehouse.gld_yields.dim_maturity d USING (maturity_key) WHERE d.curve = 'nominal' "
                "AND f.rate_date = (SELECT max(rate_date) FROM lakehouse.gld_yields.fct_curve_day) ORDER BY d.months",
                "chart": {"type": "line", "x": "maturity", "y": ["now", "year_ago"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Inflation that the market expects (% a year)",
                "sql": "SELECT rate_date, expected_inflation_5y AS over_5_years, "
                f"expected_inflation_10y AS over_10_years {_CURVE} ORDER BY 1",
                "chart": {"type": "line", "x": "rate_date", "y": ["over_5_years", "over_10_years"]},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Bonds of 10 years in the US and the euro area (% a year)",
                "sql": "SELECT rate_date, rate_10y AS united_states, euro_10y AS euro_area_rated_aaa, "
                f"euro_all_10y AS euro_area_all {_CURVE} AND euro_10y IS NOT NULL ORDER BY 1",
                "chart": {
                    "type": "line",
                    "x": "rate_date",
                    "y": ["united_states", "euro_area_rated_aaa", "euro_area_all"],
                },
                "position": {"x": 0, "y": 12, "w": 12, "h": 5},
            },
            {
                "title": "Days in a year on which bonds of 10 years paid less than those of 2 years",
                "sql": "SELECT year(rate_date) AS year, count_if(is_inverted) AS days "
                "FROM lakehouse.gld_yields.fct_curve_day GROUP BY 1 HAVING count_if(is_inverted) > 0 ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["days"]},
                "position": {"x": 0, "y": 17, "w": 12, "h": 4},
            },
        ],
    },
    "national-debt": {
        "title": "US national debt",
        "pipeline": "debt_medallion",
        "description": "What the US government owes and pays for it, from the US Treasury (needs the debt_medallion "
        "pipeline).",
        "parameters": [
            {"name": "from_year", "type": "integer", "label": "From year", "default": 2001},
        ],
        "widgets": [
            {
                "title": "Debt (trillion dollars)",
                "sql": "SELECT round(arg_max(total_usd, record_date) / 1e12, 2) AS trillion_dollars "
                "FROM lakehouse.gld_debt.fct_debt_day",
                "chart": {"type": "kpi", "y": ["trillion_dollars"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Grown in a year (%)",
                "sql": "SELECT arg_max(change_1y_pct, record_date) AS percent FROM lakehouse.gld_debt.fct_debt_day",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Interest a year (billion dollars)",
                "sql": "SELECT round(sum(interest_a_year_usd) / 1e9) AS billion_dollars "
                "FROM lakehouse.gld_debt.fct_security_month WHERE month_end = "
                "(SELECT max(month_end) FROM lakehouse.gld_debt.fct_security_month)",
                "chart": {"type": "kpi", "y": ["billion_dollars"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Debt by kind (trillion dollars)",
                "sql": f"SELECT f.month_end, d.kind, round(sum(f.total_usd) / 1e12, 3) AS trillion_dollars {_DEBT} "
                "GROUP BY 1, 2 ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month_end", "y": ["trillion_dollars"], "series": "kind"},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Average interest on the debt (% a year)",
                "sql": "SELECT f.month_end, round(100 * sum(f.interest_a_year_usd) / sum(f.total_usd), 2) AS percent "
                f"{_DEBT} AND f.avg_rate_pct IS NOT NULL GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["percent"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Interest in a year at the rates of each month (billion dollars)",
                "sql": f"SELECT f.month_end, round(sum(f.interest_a_year_usd) / 1e9) AS billion_dollars {_DEBT} "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["billion_dollars"]},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "What the interest of twelve months cost (billion dollars)",
                "sql": "SELECT month_end, round(interest_12m_usd / 1e9, 1) AS billion_dollars "
                "FROM lakehouse.gld_debt.fct_interest_month WHERE interest_12m_usd IS NOT NULL "
                "AND year(month_end) >= $from_year ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["billion_dollars"]},
                "position": {"x": 0, "y": 12, "w": 12, "h": 5},
            },
            {
                "title": "Securities now",
                "sql": "SELECT d.security, d.kind, round(f.total_usd / 1e9) AS billion_dollars, f.share_pct, "
                "f.avg_rate_pct, f.change_1y_pct "
                f"{_DEBT} AND f.month_end = (SELECT max(month_end) FROM lakehouse.gld_debt.fct_security_month) "
                "ORDER BY f.total_usd DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 17, "w": 12, "h": 5},
            },
            {
                "title": "Yield at auctions, average of a quarter (% a year)",
                "sql": "SELECT last_day(date_trunc('quarter', auction_date) + INTERVAL 2 MONTH) AS quarter_end, term, "
                "round(avg(yield_pct), 3) AS percent FROM lakehouse.gld_debt.fct_auction "
                "WHERE security_key IN ('notes', 'bonds') AND term IN ('2-Year', '10-Year', '30-Year') "
                "AND NOT is_test AND year(auction_date) >= $from_year GROUP BY 1, 2 ORDER BY 1, 2",
                "chart": {"type": "line", "x": "quarter_end", "y": ["percent"], "series": "term"},
                "position": {"x": 0, "y": 22, "w": 6, "h": 5},
            },
            {
                "title": "Who buys 10-year notes at auctions (%)",
                "sql": "SELECT auction_date, indirect_share_pct AS funds_and_foreign, direct_share_pct AS direct, "
                "dealers_share_pct AS dealers FROM lakehouse.gld_debt.fct_auction WHERE security_key = 'notes' "
                "AND term = '10-Year' AND NOT is_test AND indirect_share_pct IS NOT NULL "
                "AND year(auction_date) >= $from_year ORDER BY 1",
                "chart": {"type": "line", "x": "auction_date", "y": ["funds_and_foreign", "direct", "dealers"]},
                "position": {"x": 6, "y": 22, "w": 6, "h": 5},
            },
            {
                "title": "Newest auctions",
                "sql": "SELECT a.auction_date, d.security, a.term, round(a.sold_usd / 1e9, 1) AS billion_dollars, "
                "a.yield_pct, a.yield_change_pct, a.bid_to_cover, a.bid_to_cover_before, a.indirect_share_pct "
                "FROM lakehouse.gld_debt.fct_auction a JOIN lakehouse.gld_debt.dim_security d USING (security_key) "
                "ORDER BY 1 DESC, 2, 3 LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 27, "w": 12, "h": 6},
            },
        ],
    },
    "government-budget": {
        "title": "US government budget",
        "pipeline": "budget_medallion",
        "description": "What the US government earns and spends, and the deficit, from the US Treasury (needs the "
        "budget_medallion pipeline).",
        "parameters": [
            {"name": "from_year", "type": "integer", "label": "From year", "default": 2015},
        ],
        "widgets": [
            {
                "title": "Receipts in a year (tn $)",
                "sql": "SELECT round(arg_max(receipts_12m_usd, month_end) / 1e12, 2) AS trillion_dollars "
                "FROM lakehouse.gld_budget.fct_budget_total_month",
                "chart": {"type": "kpi", "y": ["trillion_dollars"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Spending in a year (tn $)",
                "sql": "SELECT round(arg_max(spending_12m_usd, month_end) / 1e12, 2) AS trillion_dollars "
                "FROM lakehouse.gld_budget.fct_budget_total_month",
                "chart": {"type": "kpi", "y": ["trillion_dollars"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Interest, share of receipts (%)",
                "sql": "SELECT round(arg_max(interest_share_of_receipts_pct, month_end), 1) AS percent "
                "FROM lakehouse.gld_budget.fct_budget_total_month",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Cash in the account (bn $)",
                "sql": "SELECT round(arg_max(cash_usd, record_date) / 1e9) AS billion_dollars "
                "FROM lakehouse.gld_budget.fct_cash_day",
                "chart": {"type": "kpi", "y": ["billion_dollars"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Receipts and spending of twelve months (trillion dollars)",
                "sql": "SELECT month_end, round(receipts_12m_usd / 1e12, 3) AS receipts, "
                "round(spending_12m_usd / 1e12, 3) AS spending FROM lakehouse.gld_budget.fct_budget_total_month "
                "WHERE receipts_12m_usd IS NOT NULL AND year(month_end) >= $from_year ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["receipts", "spending"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Where the money goes, last twelve months (billion dollars)",
                "sql": f"SELECT d.line_group, round(sum(f.last_12m_usd) / 1e9) AS billion_dollars {_BUDGET} "
                "AND d.side = 'Spending' GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "line_group", "y": ["billion_dollars"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Where the money comes from, last twelve months (billion dollars)",
                "sql": f"SELECT d.line_group, round(sum(f.last_12m_usd) / 1e9) AS billion_dollars {_BUDGET} "
                "AND d.side = 'Receipts' GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "line_group", "y": ["billion_dollars"]},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Interest and customs duties of twelve months (billion dollars)",
                "sql": "SELECT f.month_end, round(max(f.last_12m_usd) FILTER (f.line_key = 'net_interest') / 1e9) AS "
                "interest, round(max(f.last_12m_usd) FILTER (f.line_key = 'customs_duties') / 1e9) AS customs_duties "
                "FROM lakehouse.gld_budget.fct_budget_month f WHERE f.last_12m_usd IS NOT NULL "
                "AND year(f.month_end) >= $from_year GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["interest", "customs_duties"]},
                "position": {"x": 0, "y": 12, "w": 6, "h": 5},
            },
            {
                "title": "Cash in the account, end of the week (billion dollars)",
                "sql": "SELECT max(record_date) AS day, round(arg_max(cash_usd, record_date) / 1e9) AS billion_dollars "
                "FROM lakehouse.gld_budget.fct_cash_day WHERE year(record_date) >= $from_year "
                "GROUP BY date_trunc('week', record_date) ORDER BY 1",
                "chart": {"type": "line", "x": "day", "y": ["billion_dollars"]},
                "position": {"x": 6, "y": 12, "w": 6, "h": 5},
            },
            {
                "title": "Every tax and field of spending",
                "sql": "SELECT d.side, d.line, round(f.last_12m_usd / 1e9, 1) AS last_12m_billion, "
                f"round(f.change_1y_usd / 1e9, 1) AS change_1y_billion, f.change_1y_pct, f.share_12m_pct, "
                f"d.meaning {_BUDGET} ORDER BY 1, 3 DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 17, "w": 12, "h": 7},
            },
        ],
    },
    "european-economies": {
        "title": "European economies",
        "pipeline": "europe_medallion",
        "description": "Prices, jobs, interest and industry of European countries by month, from Eurostat (needs the "
        "europe_medallion pipeline).",
        "parameters": [
            {"name": "from_year", "type": "integer", "label": "From year", "default": 2015},
        ],
        "widgets": [
            {
                "title": "Inflation in the euro area (% in a year)",
                "sql": "SELECT arg_max(inflation_pct, month) AS percent FROM lakehouse.gld_europe.fct_country_month "
                "WHERE country_code = 'EMU' AND inflation_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Unemployment in the euro area (%)",
                "sql": "SELECT arg_max(unemployment_pct, month) AS percent FROM lakehouse.gld_europe.fct_country_month "
                "WHERE country_code = 'EMU' AND unemployment_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Industry in the euro area (% in a year)",
                "sql": "SELECT arg_max(industrial_growth_1y_pct, month) AS percent "
                "FROM lakehouse.gld_europe.fct_country_month "
                "WHERE country_code = 'EMU' AND industrial_growth_1y_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Prices in the euro area (% in a year)",
                "sql": "SELECT month, inflation_pct, core_inflation_pct, energy_inflation_pct, food_inflation_pct "
                "FROM lakehouse.gld_europe.fct_country_month WHERE country_code = 'EMU' "
                "AND inflation_pct IS NOT NULL AND year(month) >= $from_year ORDER BY 1",
                "chart": {
                    "type": "line",
                    "x": "month",
                    "y": ["inflation_pct", "core_inflation_pct", "energy_inflation_pct", "food_inflation_pct"],
                },
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Inflation in the EU and EFTA now (% in a year)",
                "sql": f"SELECT country_code, c.country_name, arg_max(f.inflation_pct, f.month) AS percent {_EUROPE} "
                "WHERE c.status IN ('EU member', 'EFTA member') AND f.inflation_pct IS NOT NULL "
                "GROUP BY 1, 2 ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["percent"]},
                "position": {"x": 0, "y": 7, "w": 12, "h": 6},
            },
            {
                "title": "Inflation by EU country now (% in a year)",
                "sql": f"SELECT c.country_name, arg_max(f.inflation_pct, f.month) AS percent {_EUROPE} "
                "WHERE c.status = 'EU member' AND f.inflation_pct IS NOT NULL GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "country_name", "y": ["percent"]},
                "position": {"x": 0, "y": 13, "w": 6, "h": 5},
            },
            {
                "title": "Unemployment by EU country now (%)",
                "sql": f"SELECT c.country_name, arg_max(f.unemployment_pct, f.month) AS percent {_EUROPE} "
                "WHERE c.status = 'EU member' AND f.unemployment_pct IS NOT NULL GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "country_name", "y": ["percent"]},
                "position": {"x": 6, "y": 13, "w": 6, "h": 5},
            },
            {
                "title": "What governments pay for about 10 years (% a year)",
                "sql": f"SELECT f.month, c.country_name, f.bond_yield_pct {_EUROPE} "
                "WHERE f.country_code IN ('DEU', 'FRA', 'ITA', 'ESP', 'GRC') AND f.bond_yield_pct IS NOT NULL "
                "AND year(f.month) >= $from_year ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month", "y": ["bond_yield_pct"], "series": "country_name"},
                "position": {"x": 0, "y": 18, "w": 12, "h": 5},
            },
        ],
    },
    "electricity": {
        "title": "Electricity of the world",
        "pipeline": "electricity_medallion",
        "description": "What countries make their electricity from, how clean it is and how that changes, from Ember "
        "under CC BY 4.0 (needs the electricity_medallion pipeline).",
        "parameters": [
            {"name": "country", "type": "string", "label": "Country, such as World, EU or India", "default": "World"},
            {"name": "year", "type": "integer", "label": "Year", "default": 2025},
        ],
        "widgets": [
            {
                "title": "Clean electricity (% renewable or nuclear)",
                "sql": f"SELECT f.clean_pct AS percent {_POWER} AND f.year = $year",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "From sun and wind (%)",
                "sql": f"SELECT f.solar_wind_pct AS percent {_POWER} AND f.year = $year",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Greenhouse gases (grams for each kWh)",
                "sql": f"SELECT f.co2_g_per_kwh AS grams {_POWER} AND f.year = $year",
                "chart": {"type": "kpi", "y": ["grams"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Electricity by source (TWh)",
                "sql": "SELECT f.year, CASE WHEN s.source_key = 'bioenergy' THEN 'Other renewables' "
                "ELSE s.source_name END AS source, round(sum(f.generation_twh), 2) AS twh "
                "FROM lakehouse.gld_electricity.fct_source_year f "
                "JOIN lakehouse.gld_electricity.dim_source s USING (source_key) "
                "JOIN lakehouse.gld_electricity.dim_country c USING (country_code) "
                "WHERE c.country_name = $country AND f.year >= 2000 GROUP BY 1, 2 ORDER BY 1, min(s.sort_order)",
                "chart": {"type": "area", "x": "year", "y": ["twh"], "series": "source", "stacked": True},
                "position": {"x": 0, "y": 2, "w": 12, "h": 6},
            },
            {
                "title": "Clean electricity by country (%, the newest of three years)",
                "sql": "SELECT f.country_code, c.country_name, arg_max(f.clean_pct, f.year) AS clean_pct, "
                "max(f.year) AS year "
                "FROM lakehouse.gld_electricity.fct_country_year f "
                "JOIN lakehouse.gld_electricity.dim_country c USING (country_code) "
                "WHERE NOT c.is_group AND f.year BETWEEN $year - 2 AND $year AND f.clean_pct IS NOT NULL "
                "GROUP BY 1, 2 ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["clean_pct"]},
                "position": {"x": 0, "y": 8, "w": 12, "h": 7},
            },
            {
                "title": "Largest growth of solar (TWh more than the year before)",
                "sql": "SELECT c.country_name, f.change_1y_twh AS more_twh "
                "FROM lakehouse.gld_electricity.fct_source_year f "
                "JOIN lakehouse.gld_electricity.dim_country c USING (country_code) "
                "WHERE NOT c.is_group AND f.year = $year AND f.source_key = 'solar' AND f.change_1y_twh > 0 "
                "ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country_name", "y": ["more_twh"]},
                "position": {"x": 0, "y": 15, "w": 6, "h": 5},
            },
            {
                "title": "Sun and wind by month (% of the electricity)",
                "sql": "SELECT f.month, f.solar_wind_pct AS percent FROM lakehouse.gld_electricity.fct_country_month f "
                "JOIN lakehouse.gld_electricity.dim_country c USING (country_code) "
                "WHERE c.country_name = $country ORDER BY f.month",
                "chart": {"type": "line", "x": "month", "y": ["percent"]},
                "position": {"x": 6, "y": 15, "w": 6, "h": 5},
            },
            {
                "title": "Countries",
                "sql": "SELECT c.country_name, round(f.generation_twh, 1) AS made_twh, "
                "round(f.demand_twh, 1) AS used_twh, round(f.net_imports_twh, 1) AS net_imports_twh, f.clean_pct, "
                "f.solar_wind_pct, f.co2_g_per_kwh, f.demand_change_1y_pct "
                "FROM lakehouse.gld_electricity.fct_country_year f "
                "JOIN lakehouse.gld_electricity.dim_country c USING (country_code) "
                "WHERE NOT c.is_group AND f.year = $year ORDER BY f.demand_twh DESC NULLS LAST",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 6},
            },
        ],
    },
    "central-banks": {
        "title": "Central banks",
        "pipeline": "central_banks_medallion",
        "description": "What central banks ask for money, when they raise and cut, and what is left after inflation, "
        "from the Bank for International Settlements (needs the central_banks_medallion pipeline).",
        "parameters": [
            {
                "name": "country",
                "type": "string",
                "label": "Country, such as Sweden or Euro area",
                "default": "United States",
            },
        ],
        "widgets": [
            {
                "title": "Policy rate now (%)",
                "sql": f"SELECT f.policy_rate_pct AS percent {_BANK} AND f.policy_rate_pct IS NOT NULL "
                "ORDER BY f.month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Newest inflation (%)",
                "sql": f"SELECT round(f.inflation_pct, 1) AS percent {_BANK} AND f.inflation_pct IS NOT NULL "
                "ORDER BY f.month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Policy rate minus inflation (points)",
                "sql": f"SELECT round(f.real_rate_pct, 1) AS points {_BANK} AND f.real_rate_pct IS NOT NULL "
                "ORDER BY f.month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["points"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Policy rate and inflation (%)",
                "sql": f"SELECT f.month, f.policy_rate_pct AS policy_rate, f.inflation_pct AS inflation {_BANK} "
                "AND f.month >= DATE '2000-01-01' ORDER BY f.month",
                "chart": {"type": "line", "x": "month", "y": ["policy_rate", "inflation"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 6},
            },
            {
                "title": "Policy rate by country (%, now)",
                "sql": "SELECT f.country_code, c.country_name, arg_max(f.policy_rate_pct, f.month) AS percent, "
                "max(f.month) AS month FROM lakehouse.gld_central_banks.fct_country_month f "
                "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) "
                "WHERE NOT c.is_group AND f.policy_rate_pct IS NOT NULL "
                "AND f.month >= current_date - INTERVAL 1 YEAR GROUP BY 1, 2 ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["percent"]},
                "position": {"x": 0, "y": 8, "w": 12, "h": 7},
            },
            {
                "title": "Central banks that raised or cut, by year",
                "sql": "SELECT year(changed_on) AS year, count(DISTINCT country_code) FILTER (direction = 'raise') "
                "AS raised, count(DISTINCT country_code) FILTER (direction = 'cut') AS cut "
                "FROM lakehouse.gld_central_banks.fct_rate_change WHERE changed_on >= DATE '2000-01-01' "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["raised", "cut"]},
                "position": {"x": 0, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "Newest decisions",
                "sql": "SELECT r.changed_on, c.country_name, r.direction, r.previous_rate_pct AS from_pct, "
                "r.rate_pct AS to_pct FROM lakehouse.gld_central_banks.fct_rate_change r "
                "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) ORDER BY 1 DESC, 2 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "Rate and inflation of each country",
                "sql": "SELECT c.country_name, arg_max(f.policy_rate_pct, f.month) AS policy_rate_pct, "
                "round(arg_max(f.inflation_pct, f.month), 1) AS inflation_pct, "
                "round(arg_max(f.real_rate_pct, f.month), 1) AS real_rate_pct, "
                "max(f.month) FILTER (f.inflation_pct IS NOT NULL) AS inflation_of "
                "FROM lakehouse.gld_central_banks.fct_country_month f "
                "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) "
                "WHERE f.month >= current_date - INTERVAL 1 YEAR GROUP BY 1 ORDER BY 4 DESC NULLS LAST",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 21, "w": 12, "h": 6},
            },
            {
                "title": "House prices after inflation, since a year ago (%)",
                "sql": "SELECT f.country_code, c.country_name, arg_max(f.real_change_1y_pct, f.quarter_end) AS "
                "percent, max(f.quarter_end) AS quarter_end FROM lakehouse.gld_central_banks.fct_country_quarter f "
                "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) WHERE NOT c.is_group "
                "AND f.real_change_1y_pct IS NOT NULL AND f.quarter_end >= current_date - INTERVAL 1 YEAR "
                "GROUP BY 1, 2 ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["percent"]},
                "position": {"x": 0, "y": 27, "w": 6, "h": 6},
            },
            {
                "title": "House prices of the chosen country (2010 = 100)",
                "sql": "SELECT f.quarter_end, f.price_index_2010 AS house_prices, f.real_price_index_2010 AS "
                "after_inflation FROM lakehouse.gld_central_banks.fct_country_quarter f "
                "JOIN lakehouse.gld_central_banks.dim_country c USING (country_code) "
                "WHERE c.country_name = $country ORDER BY 1",
                "chart": {"type": "line", "x": "quarter_end", "y": ["house_prices", "after_inflation"]},
                "position": {"x": 6, "y": 27, "w": 6, "h": 6},
            },
        ],
    },
    "us-banks": {
        "title": "Banks of the United States",
        "pipeline": "us_banks_medallion",
        "description": "Deposits, hidden losses and failures of American banks, from the Federal Deposit Insurance "
        "Corporation (needs the us_banks_medallion pipeline).",
        "parameters": [
            {
                "name": "bank",
                "type": "string",
                "label": "Bank, by its full name",
                "default": "Silicon Valley Bank",
            },
        ],
        "widgets": [
            {
                "title": "Insured banks",
                "sql": f"SELECT count(*) AS banks {_US_BANKS} WHERE {_NEWEST_QUARTER}",
                "chart": {"type": "kpi", "y": ["banks"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Profit of a quarter (bn $)",
                "sql": f"SELECT round(sum(q.net_income_usd) / 1e9, 1) AS billion {_US_BANKS} WHERE {_NEWEST_QUARTER}",
                "chart": {"type": "kpi", "y": ["billion"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Hidden losses (% of equity)",
                "sql": "SELECT round(100 * sum(q.hidden_loss_usd) / sum(q.equity_usd), 1) AS percent "
                f"{_US_BANKS} WHERE {_NEWEST_QUARTER}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Failures in the last 12 months",
                "sql": "SELECT count(*) AS failures FROM lakehouse.gld_us_banks.fct_bank_failure "
                "WHERE kind = 'failure' AND failed_on > current_date - INTERVAL 1 YEAR",
                "chart": {"type": "kpi", "y": ["failures"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Hidden losses of all banks (billion dollars)",
                "sql": "SELECT q.quarter_end, round(sum(q.hidden_loss_usd) / 1e9, 1) AS billion_dollars "
                f"{_US_BANKS} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "quarter_end", "y": ["billion_dollars"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Bank failures by year",
                "sql": "SELECT y.year, count(f.failure_id) AS failures "
                "FROM (SELECT unnest(range(1934, year(current_date) + 1)) AS year) y "
                "LEFT JOIN lakehouse.gld_us_banks.fct_bank_failure f ON year(f.failed_on) = y.year "
                "AND f.kind = 'failure' GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["failures"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Deposits of the chosen bank (billion dollars)",
                "sql": "SELECT q.quarter_end, round(q.domestic_deposits_usd / 1e9, 2) AS deposits, "
                f"round(q.uninsured_deposits_usd / 1e9, 2) AS not_insured {_US_BANKS} "
                "WHERE b.bank_name = $bank ORDER BY 1",
                "chart": {"type": "line", "x": "quarter_end", "y": ["deposits", "not_insured"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Hidden losses of the chosen bank (% of equity)",
                "sql": f"SELECT q.quarter_end, q.hidden_loss_pct_of_equity AS percent {_US_BANKS} "
                "WHERE b.bank_name = $bank ORDER BY 1",
                "chart": {"type": "line", "x": "quarter_end", "y": ["percent"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Large banks with the most deposits that are not insured",
                "sql": "SELECT b.bank_name, b.city, b.state_code, round(q.assets_usd / 1e9, 1) AS assets_bn, "
                f"q.uninsured_pct, q.hidden_loss_pct_of_equity, q.equity_pct, q.bad_loans_pct {_US_BANKS} "
                f"WHERE {_NEWEST_QUARTER} AND q.assets_usd > 1e10 ORDER BY q.uninsured_pct DESC NULLS LAST LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 12, "h": 6},
            },
            {
                "title": "Failures by state since 2008",
                "sql": "SELECT s.state_code, count(*) AS failures FROM lakehouse.gld_us_banks.fct_bank_failure f "
                "JOIN lakehouse.gld_us_banks.dim_state s USING (state_code) "
                "WHERE f.kind = 'failure' AND f.failed_on >= DATE '2008-01-01' GROUP BY 1 ORDER BY 2 DESC, 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["failures"]},
                "position": {"x": 0, "y": 20, "w": 5, "h": 6},
            },
            {
                "title": "Newest failures",
                "sql": "SELECT f.failed_on, f.bank_name, f.city, f.state_code, round(f.assets_usd / 1e6) AS assets_m, "
                "round(f.loss_usd / 1e6) AS loss_m, f.acquirer FROM lakehouse.gld_us_banks.fct_bank_failure f "
                "WHERE f.kind = 'failure' ORDER BY 1 DESC, 2 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 5, "y": 20, "w": 7, "h": 6},
            },
            {
                "title": "Where banks failed since 2008 (million dollars of assets)",
                "sql": "SELECT f.bank_name || ', ' || f.city || ' ' || year(f.failed_on) AS bank, b.latitude, "
                "b.longitude, round(f.assets_usd / 1e6) AS million_dollars "
                "FROM lakehouse.gld_us_banks.fct_bank_failure f "
                "JOIN lakehouse.gld_us_banks.dim_bank b USING (bank_id) WHERE f.kind = 'failure' "
                "AND f.failed_on >= DATE '2008-01-01' AND b.latitude IS NOT NULL ORDER BY 4 DESC",
                "chart": {"type": "map", "places": "points", "x": "bank", "y": ["million_dollars"]},
                "position": {"x": 0, "y": 26, "w": 12, "h": 8},
            },
        ],
    },
    "house-prices": {
        "title": "US house prices",
        "pipeline": "house_prices_medallion",
        "description": "Where in America houses get dearer or cheaper, by state and city since 1975, from the Federal "
        "Housing Finance Agency (needs the house_prices_medallion pipeline).",
        "parameters": [
            {
                "name": "place",
                "type": "string",
                "label": "State or city, such as Texas or Austin-Round Rock-San Marcos, TX",
                "default": "California",
            },
        ],
        "widgets": [
            {
                "title": "US, since a year ago (%)",
                "sql": f"SELECT f.change_1y_pct AS percent {_HOUSES} WHERE d.kind = 'country' AND {_LAST_PRICES}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Five years (%)",
                "sql": f"SELECT f.change_5y_pct AS percent {_HOUSES} WHERE d.kind = 'country' AND {_LAST_PRICES}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "States with falling prices",
                "sql": f"SELECT count(*) AS states {_HOUSES} WHERE d.kind = 'state' AND {_LAST_PRICES} "
                "AND f.change_1y_pct < 0",
                "chart": {"type": "kpi", "y": ["states"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Cities with falling prices (%)",
                "sql": "SELECT round(100.0 * count_if(f.change_1y_pct < 0) / count(*), 1) AS percent "
                f"{_HOUSES} WHERE d.kind = 'metro' AND {_LAST_PRICES}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "House prices since a year ago (%)",
                "sql": f"SELECT d.state_code, f.change_1y_pct AS percent {_HOUSES} "
                f"WHERE d.kind = 'state' AND {_LAST_PRICES} ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["percent"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Since 2000 (average of 2000 = 100)",
                "sql": f"SELECT d.state_code, f.price_index {_HOUSES} "
                f"WHERE d.kind = 'state' AND {_LAST_PRICES} ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["price_index"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "The chosen place and the country (average of 2000 = 100)",
                "sql": f"SELECT f.quarter_end, d.place_name, f.price_index {_HOUSES} "
                "WHERE d.kind = 'country' OR d.place_name = $place ORDER BY 1, 2",
                "chart": {"type": "line", "x": "quarter_end", "y": ["price_index"], "series": "place_name"},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Below the highest price so far (%)",
                "sql": f"SELECT f.quarter_end, d.place_name, f.below_peak_pct AS percent {_HOUSES} "
                "WHERE d.kind = 'country' OR d.place_name = $place ORDER BY 1, 2",
                "chart": {"type": "line", "x": "quarter_end", "y": ["percent"], "series": "place_name"},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "United States by month, since a year ago (%)",
                "sql": "SELECT month_end, change_1y_pct AS percent FROM lakehouse.gld_house_prices.fct_place_month "
                "WHERE place_code = 'USA' AND change_1y_pct IS NOT NULL ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["percent"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Cities that rose most in a year (%)",
                "sql": f"SELECT d.place_name, f.change_1y_pct AS percent {_HOUSES} "
                f"WHERE d.kind = 'metro' AND {_LAST_PRICES} ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "place_name", "y": ["percent"]},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "All cities",
                "sql": "SELECT d.place_name, d.division_name, f.change_1y_pct, f.change_5y_pct, f.below_peak_pct, "
                f"f.price_index {_HOUSES} WHERE d.kind = 'metro' AND {_LAST_PRICES} ORDER BY 3 DESC, 1",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 6},
            },
        ],
    },
    "foreign-holders": {
        "title": "Foreign holders of US securities",
        "pipeline": "foreign_holdings_medallion",
        "description": "Who abroad lends to the United States and owns its companies, by country and month since 2020, "
        "from the US Treasury (needs the foreign_holdings_medallion pipeline).",
        "parameters": [
            {
                "name": "country",
                "type": "string",
                "label": "Country as the Treasury writes it, such as China, Mainland",
                "default": "Japan",
            },
        ],
        "widgets": [
            {
                "title": "US debt held abroad (bn $)",
                "sql": f"SELECT round(f.treasuries_usd / 1e9) AS billions {_HOLDERS} "
                f"WHERE d.country_code = 'WLD' AND {_LAST_HOLDINGS}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "In a year (bn $)",
                "sql": f"SELECT round(f.treasuries_change_1y_usd / 1e9) AS billions {_HOLDERS} "
                f"WHERE d.country_code = 'WLD' AND {_LAST_HOLDINGS}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Held by central banks (%)",
                "sql": "SELECT treasuries_share_pct AS percent FROM lakehouse.gld_foreign_holdings.fct_sector_month "
                "WHERE sector = 'official' ORDER BY month_end DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "US stocks abroad (bn $)",
                "sql": f"SELECT round(f.stocks_usd / 1e9) AS billions {_HOLDERS} "
                f"WHERE d.country_code = 'WLD' AND {_LAST_HOLDINGS}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "US government debt held (bn $)",
                "sql": f"SELECT d.country_code, round(f.treasuries_usd / 1e9, 1) AS billions {_HOLDERS} "
                f"WHERE NOT d.is_group AND f.treasuries_usd IS NOT NULL AND {_LAST_HOLDINGS} ORDER BY 2 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["billions"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "American stocks held (bn $)",
                "sql": f"SELECT d.country_code, round(f.stocks_usd / 1e9, 1) AS billions {_HOLDERS} "
                f"WHERE NOT d.is_group AND f.stocks_usd IS NOT NULL AND {_LAST_HOLDINGS} ORDER BY 2 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["billions"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Largest holders of US government debt (bn $)",
                "sql": f"SELECT d.country_name, round(f.treasuries_usd / 1e9, 1) AS billions {_HOLDERS} "
                f"WHERE NOT d.is_group AND {_LAST_HOLDINGS} ORDER BY 2 DESC NULLS LAST LIMIT 12",
                "chart": {"type": "bar", "x": "country_name", "y": ["billions"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Largest changes in a year (bn $)",
                "sql": f"SELECT d.country_name, round(f.treasuries_change_1y_usd / 1e9, 1) AS billions {_HOLDERS} "
                f"WHERE NOT d.is_group AND f.treasuries_change_1y_usd IS NOT NULL AND {_LAST_HOLDINGS} "
                "ORDER BY abs(f.treasuries_change_1y_usd) DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country_name", "y": ["billions"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "The chosen country: US government debt held (bn $)",
                "sql": "SELECT f.month_end, round(f.treasuries_long_usd / 1e9, 1) AS bonds, "
                f"round(f.treasuries_short_usd / 1e9, 1) AS bills {_HOLDERS} "
                "WHERE d.country_name = $country ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["bonds", "bills"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Central banks and private investors: US government debt (bn $)",
                "sql": "SELECT month_end, sector, round(treasuries_usd / 1e9) AS billions "
                "FROM lakehouse.gld_foreign_holdings.fct_sector_month ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month_end", "y": ["billions"], "series": "sector"},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "All countries, both ways (bn $)",
                "sql": "SELECT d.country_name, d.region, round(f.treasuries_usd / 1e9, 1) AS us_debt, "
                "round(f.stocks_usd / 1e9, 1) AS us_stocks, round(f.corporate_bonds_usd / 1e9, 1) AS us_bonds, "
                "round(f.stocks_held_by_us_usd / 1e9, 1) AS its_stocks_held_by_americans, "
                "round(f.government_bonds_held_by_us_usd / 1e9, 1) AS its_debt_held_by_americans "
                f"{_HOLDERS} WHERE NOT d.is_group AND {_LAST_HOLDINGS} ORDER BY 3 DESC NULLS LAST, 1",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 6},
            },
        ],
    },
    "government-grants": {
        "title": "US government grants",
        "pipeline": "grants_medallion",
        "description": "Which states, programmes and recipients get federal money, in the newest fiscal year that is "
        "published in whole, from USAspending.gov (needs the grants_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Fiscal year",
                "sql": f"SELECT 'FY ' || {_GRANT_YEAR} AS fiscal_year",
                "chart": {"type": "kpi", "y": ["fiscal_year"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Grants (bn $)",
                "sql": "SELECT round(sum(amount_usd) / 1e9) AS billions FROM lakehouse.gld_grants.fct_agency_year "
                f"WHERE fiscal_year = {_GRANT_YEAR}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Change in a year (%)",
                "sql": "SELECT round(100 * (sum(amount_usd) FILTER (fiscal_year = y) "
                "/ sum(amount_usd) FILTER (fiscal_year = y - 1) - 1), 1) AS percent "
                f"FROM lakehouse.gld_grants.fct_agency_year, (SELECT {_GRANT_YEAR} AS y)",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Medicaid (% of all)",
                "sql": "SELECT round(share_pct, 1) AS percent FROM lakehouse.gld_grants.fct_program_year "
                f"WHERE program_code = '93.778' AND fiscal_year = {_GRANT_YEAR}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Grants without Medicaid, $ for each person",
                "sql": f"SELECT d.state_code, round(f.other_usd_per_person) AS usd_per_person {_GRANT_PLACES} "
                "AND d.kind = 'state' AND d.state_code <> 'DC' ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["usd_per_person"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Medicaid, $ for each person in the state",
                "sql": "SELECT d.state_code, round(f.medicaid_usd / d.population) AS usd_per_person "
                f"{_GRANT_PLACES} AND d.kind = 'state' ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["usd_per_person"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Medicaid and all other grants (bn $)",
                "sql": "SELECT CAST(fiscal_year AS VARCHAR) AS fiscal_year, "
                "round(sum(medicaid_usd) / 1e9) AS medicaid, round(sum(other_usd) / 1e9) AS other "
                "FROM lakehouse.gld_grants.fct_place_year "
                "WHERE is_complete GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "fiscal_year", "y": ["medicaid", "other"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Grants used abroad (million $)",
                "sql": f"SELECT d.country_code, round(f.amount_usd / 1e6) AS millions {_GRANT_PLACES} "
                "AND d.kind = 'country' AND f.amount_usd > 0 ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "countries", "x": "country_code", "y": ["millions"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "The largest programmes",
                "sql": "SELECT round(f.amount_usd / 1e9, 1) AS billions, "
                "round(f.change_1y_pct, 1) AS change_1y_pct, d.program_name "
                "FROM lakehouse.gld_grants.fct_program_year f "
                "JOIN lakehouse.gld_grants.dim_program d USING (program_code) "
                f"WHERE f.fiscal_year = {_GRANT_YEAR} ORDER BY 1 DESC LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Programmes that lost the most (bn $)",
                "sql": "SELECT round((f.amount_usd - p.amount_usd) / 1e9, 1) AS change_bn, "
                "round(f.amount_usd / 1e9, 1) AS billions, d.program_name "
                "FROM lakehouse.gld_grants.fct_program_year f "
                "JOIN lakehouse.gld_grants.fct_program_year p ON p.program_code = f.program_code "
                "AND p.fiscal_year = f.fiscal_year - 1 "
                "JOIN lakehouse.gld_grants.dim_program d ON d.program_code = f.program_code "
                f"WHERE f.fiscal_year = {_GRANT_YEAR} ORDER BY f.amount_usd - p.amount_usd LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Who gets the most",
                "sql": "SELECT round(f.amount_usd / 1e9, 1) AS billions, "
                "round(f.change_1y_pct, 1) AS change_1y_pct, d.recipient_name "
                "FROM lakehouse.gld_grants.fct_recipient_year f JOIN lakehouse.gld_grants.dim_recipient d USING (uei) "
                f"WHERE f.fiscal_year = {_GRANT_YEAR} ORDER BY f.amount_usd DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 6},
            },
        ],
    },
    "government-contracts": {
        "title": "US government contracts",
        "pipeline": "contracts_medallion",
        "description": "What the US government buys, from which companies and where, in the newest fiscal year that is "
        "published in whole, from USAspending.gov (needs the contracts_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Fiscal year",
                "sql": f"SELECT 'FY ' || {_CONTRACT_YEAR} AS fiscal_year",
                "chart": {"type": "kpi", "y": ["fiscal_year"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Contracts (bn $)",
                "sql": "SELECT round(sum(amount_usd) / 1e9) AS billions FROM lakehouse.gld_contracts.fct_agency_year "
                f"WHERE fiscal_year = {_CONTRACT_YEAR}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Change in a year (%)",
                "sql": "SELECT round(100 * (sum(amount_usd) FILTER (fiscal_year = y) "
                "/ sum(amount_usd) FILTER (fiscal_year = y - 1) - 1), 1) AS percent "
                f"FROM lakehouse.gld_contracts.fct_agency_year, (SELECT {_CONTRACT_YEAR} AS y)",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Armed forces (% of all)",
                "sql": "SELECT round(share_pct, 1) AS percent FROM lakehouse.gld_contracts.fct_agency_year "
                f"WHERE agency_code = 'DOD' AND fiscal_year = {_CONTRACT_YEAR}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Contracts by state (bn $)",
                "sql": f"SELECT d.state_code, round(f.amount_usd / 1e9, 1) AS billions {_CONTRACT_PLACES} "
                "AND d.kind = 'state' ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["billions"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Work done abroad (million $)",
                "sql": f"SELECT d.country_code, round(f.amount_usd / 1e6) AS millions {_CONTRACT_PLACES} "
                "AND d.kind = 'country' AND f.amount_usd > 0 ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "countries", "x": "country_code", "y": ["millions"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Companies with the most contracts (bn $)",
                "sql": "SELECT d.company, round(sum(f.amount_usd) / 1e9, 1) AS billions "
                "FROM lakehouse.gld_contracts.fct_company_year f "
                "JOIN lakehouse.gld_contracts.dim_company d USING (uei) "
                f"WHERE f.fiscal_year = {_CONTRACT_YEAR} GROUP BY 1 ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "company", "y": ["billions"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "All contracts by fiscal year (bn $)",
                "sql": "SELECT CAST(fiscal_year AS VARCHAR) AS fiscal_year, round(sum(amount_usd) / 1e9) AS billions "
                "FROM lakehouse.gld_contracts.fct_agency_year WHERE is_complete GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "fiscal_year", "y": ["billions"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "What it buys: the largest industries",
                "sql": "SELECT round(f.amount_usd / 1e9, 1) AS billions, round(f.share_pct, 1) AS share_pct, "
                "round(f.change_1y_pct, 1) AS change_1y_pct, d.industry_name, d.sector "
                "FROM lakehouse.gld_contracts.fct_industry_year f "
                "JOIN lakehouse.gld_contracts.dim_industry d USING (industry_code) "
                f"WHERE f.fiscal_year = {_CONTRACT_YEAR} ORDER BY 1 DESC LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 12, "h": 6},
            },
            {
                "title": "Who buys: the agencies",
                "sql": "SELECT round(f.amount_usd / 1e9, 2) AS billions, "
                "round(f.change_1y_pct, 1) AS change_1y_pct, d.agency_name "
                "FROM lakehouse.gld_contracts.fct_agency_year f "
                "JOIN lakehouse.gld_contracts.dim_agency d USING (agency_code) "
                f"WHERE f.fiscal_year = {_CONTRACT_YEAR} ORDER BY 1 DESC LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 6, "h": 6},
            },
            {
                "title": "For each person who lives there ($)",
                "sql": f"SELECT d.place_name, round(f.usd_per_person) AS usd_per_person {_CONTRACT_PLACES} "
                "AND d.kind = 'state' ORDER BY 2 DESC LIMIT 15",
                "chart": {"type": "bar", "x": "place_name", "y": ["usd_per_person"]},
                "position": {"x": 6, "y": 20, "w": 6, "h": 6},
            },
        ],
    },
    "complaints": {
        "title": "Complaints about banks and lenders",
        "pipeline": "complaints_medallion",
        "description": "What people complain about to the US Consumer Financial Protection Bureau: companies, "
        "products, problems and states in the last four quarters (needs the complaints_medallion pipeline).",
        "parameters": [
            {
                "name": "product",
                "type": "string",
                "label": "Product, such as Mortgages, Bank accounts or Credit and prepaid cards",
                "default": "Bank accounts",
            },
        ],
        "widgets": [
            {
                "title": "Newest quarter ends",
                "sql": f"SELECT strftime({_COMPLAINTS_NOW}, '%d %b %Y') AS quarter_end",
                "chart": {"type": "kpi", "y": ["quarter_end"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Complaints (thousands)",
                "sql": "SELECT round(sum(complaints) / 1e3) AS thousands "
                f"FROM lakehouse.gld_complaints.fct_product_quarter WHERE quarter_end = {_COMPLAINTS_NOW}",
                "chart": {"type": "kpi", "y": ["thousands"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "About credit reports (%)",
                "sql": "SELECT round(share_pct, 1) AS percent FROM lakehouse.gld_complaints.fct_product_quarter "
                f"WHERE product_key = 'credit_reporting' AND quarter_end = {_COMPLAINTS_NOW}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Answered in time (%)",
                "sql": "SELECT round(sum(timely_pct * complaints) / sum(complaints), 1) AS percent "
                f"FROM lakehouse.gld_complaints.fct_product_quarter WHERE quarter_end = {_COMPLAINTS_NOW}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Companies with the most complaints about this product",
                "sql": "SELECT f.company, sum(f.complaints) AS complaints "
                "FROM lakehouse.gld_complaints.fct_company_quarter f "
                "JOIN lakehouse.gld_complaints.dim_product p USING (product_key) "
                f"WHERE p.product = $product AND f.{_COMPLAINTS_YEAR} GROUP BY 1 ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "company", "y": ["complaints"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "This product: complaints per 100,000 people",
                "sql": "SELECT f.state_code, round(sum(f.per_100k_people), 1) AS per_100k "
                "FROM lakehouse.gld_complaints.fct_state_quarter f "
                "JOIN lakehouse.gld_complaints.dim_product p USING (product_key) "
                "JOIN lakehouse.gld_complaints.dim_state s USING (state_code) "
                f"WHERE p.product = $product AND s.kind = 'state' AND f.{_COMPLAINTS_YEAR} GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["per_100k"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "This product by quarter",
                "sql": "SELECT f.quarter_end, f.complaints FROM lakehouse.gld_complaints.fct_product_quarter f "
                "JOIN lakehouse.gld_complaints.dim_product p USING (product_key) WHERE p.product = $product ORDER BY 1",
                "chart": {"type": "line", "x": "quarter_end", "y": ["complaints"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 5},
            },
            {
                "title": "What is wrong with this product",
                "sql": "SELECT f.issue, sum(f.complaints) AS complaints "
                "FROM lakehouse.gld_complaints.fct_issue_quarter f "
                "JOIN lakehouse.gld_complaints.dim_product p USING (product_key) "
                f"WHERE p.product = $product AND f.{_COMPLAINTS_YEAR} GROUP BY 1 ORDER BY 2 DESC LIMIT 10",
                "chart": {"type": "bar", "x": "issue", "y": ["complaints"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 5},
            },
            {
                "title": "All products, newest quarter",
                "sql": "SELECT f.complaints, round(f.change_1y_pct, 1) AS change_1y_pct, "
                "round(f.timely_pct, 1) AS timely_pct, round(f.money_back_pct, 1) AS money_back_pct, "
                "round(f.other_relief_pct, 1) AS other_relief_pct, p.product "
                "FROM lakehouse.gld_complaints.fct_product_quarter f "
                "JOIN lakehouse.gld_complaints.dim_product p USING (product_key) "
                f"WHERE f.quarter_end = {_COMPLAINTS_NOW} ORDER BY 1 DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 13, "w": 12, "h": 5},
            },
        ],
    },
    "hedge-funds": {
        "title": "Hedge funds and funding markets",
        "pipeline": "funding_medallion",
        "description": "How large US hedge funds are, how much they borrow and what they bet on, and the markets where "
        "they and others borrow for a night (needs the funding_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Hedge funds: newest quarter",
                "sql": f"SELECT strftime({_FUNDS_NOW}, '%d %b %Y') AS quarter_end",
                "chart": {"type": "kpi", "y": ["quarter_end"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Net assets (bn USD)",
                "sql": f"SELECT round(net_assets_usd / 1e9) AS billions {_ALL_FUNDS}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Borrowed (bn USD)",
                "sql": f"SELECT round(borrowing_usd / 1e9) AS billions {_ALL_FUNDS}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Repo rate, overnight (%)",
                "sql": "SELECT round(rate_pct, 2) AS percent FROM lakehouse.gld_funding.fct_repo_day "
                "WHERE market_key = 'dvp' AND part = 'Overnight' AND rate_pct IS NOT NULL ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Borrowed by hedge funds, by lender (bn USD)",
                "sql": "SELECT quarter_end, lender, round(borrowing_usd / 1e9) AS billions "
                "FROM lakehouse.gld_funding.fct_lender_quarter ORDER BY 1, 2",
                "chart": {"type": "line", "x": "quarter_end", "y": ["billions"], "series": "lender"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Assets for each dollar of the investors",
                "sql": "SELECT s.strategy, round(f.leverage, 1) AS leverage "
                "FROM lakehouse.gld_funding.fct_strategy_quarter f "
                "JOIN lakehouse.gld_funding.dim_strategy s USING (strategy_key) "
                f"WHERE f.quarter_end = {_FUNDS_NOW} ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "strategy", "y": ["leverage"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Bets up and down (bn USD)",
                "sql": "SELECT asset_class, round(long_usd / 1e9) AS up, round(-short_usd / 1e9) AS down "
                f"FROM lakehouse.gld_funding.fct_exposure_quarter WHERE quarter_end = {_FUNDS_NOW} "
                "ORDER BY exposure_usd DESC",
                "chart": {"type": "bar", "x": "asset_class", "y": ["up", "down"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "What they say a shock would cost (% of net assets)",
                "sql": "SELECT middle_fund_pct AS middle, worst_20th_pct AS worst, scenario "
                "FROM lakehouse.gld_funding.fct_stress_quarter "
                f"WHERE quarter_end = {_FUNDS_NOW} ORDER BY 2",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Repo rates in the last year (%)",
                "sql": "SELECT f.day, m.market, round(f.rate_pct, 2) AS percent "
                "FROM lakehouse.gld_funding.fct_repo_day f "
                "JOIN lakehouse.gld_funding.dim_repo_market m USING (market_key) WHERE f.kind = 'total' "
                "AND f.day > (SELECT max(day) FROM lakehouse.gld_funding.fct_repo_day) - INTERVAL 1 YEAR ORDER BY 1, 2",
                "chart": {"type": "line", "x": "day", "y": ["percent"], "series": "market"},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "What money market funds hold (bn USD)",
                "sql": "SELECT month_end, asset, round(amount_usd / 1e9) AS billions "
                "FROM lakehouse.gld_funding.fct_money_fund_month ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month_end", "y": ["billions"], "series": "asset"},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Hedge funds by strategy, newest quarter",
                "sql": "SELECT f.funds, round(f.net_assets_usd / 1e9) AS net_assets_bn, "
                "round(f.borrowing_usd / 1e9) AS borrowed_bn, round(f.exposure_usd / 1e9) AS bets_bn, "
                "round(f.net_return_pct, 1) AS net_return_pct, round(f.cash_pct, 1) AS cash_pct, s.strategy "
                "FROM lakehouse.gld_funding.fct_strategy_quarter f "
                "JOIN lakehouse.gld_funding.dim_strategy s USING (strategy_key) "
                f"WHERE f.quarter_end = {_FUNDS_NOW} ORDER BY 2 DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 5},
            },
        ],
    },
    "economic-outlook": {
        "title": "Large economies and their forecasts",
        "pipeline": "economies_medallion",
        "description": "Inflation, unemployment, interest rates and growth of 51 countries now, and what the OECD "
        "expects for them (needs the economies_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Inflation, USA (%)",
                "sql": f"SELECT round(n.value, 1) AS percent {_ECONOMY_NOW} 'Inflation' AND n.economy_code = 'USA'",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Inflation, euro area (%)",
                "sql": f"SELECT round(n.value, 1) AS percent {_ECONOMY_NOW} 'Inflation' AND n.economy_code = 'EURO'",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "World growth, this year (%)",
                "sql": f"SELECT round(gdp_growth_pct, 1) AS percent {_WORLD} ORDER BY year LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "World growth, next year (%)",
                "sql": f"SELECT round(gdp_growth_pct, 1) AS percent {_WORLD} ORDER BY year LIMIT 1 OFFSET 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Inflation now (% in a year)",
                "sql": "SELECT n.economy_code, e.economy, round(n.value, 1) AS percent, n.period_end "
                f"{_ECONOMY_NOW} 'Inflation' AND e.kind = 'country' ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "economy_code", "y": ["percent"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 7},
            },
            {
                "title": "Unemployment since 2000 (%)",
                "sql": "SELECT m.month_end, e.economy, m.unemployment_pct AS percent "
                "FROM lakehouse.gld_economies.fct_economy_month m "
                "JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
                "WHERE m.economy_code IN ('USA', 'EURO', 'JPN', 'GBR', 'CAN') AND m.unemployment_pct IS NOT NULL "
                "ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month_end", "y": ["percent"], "series": "economy"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 6},
            },
            {
                "title": "Interest rate for ten years (%)",
                "sql": "SELECT m.month_end, e.economy, round(m.long_rate_pct, 2) AS percent "
                "FROM lakehouse.gld_economies.fct_economy_month m "
                "JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
                "WHERE m.economy_code IN ('USA', 'DEU', 'JPN', 'GBR', 'ITA') AND m.long_rate_pct IS NOT NULL "
                "ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month_end", "y": ["percent"], "series": "economy"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 6},
            },
            {
                "title": "Growth that the OECD expects next year (%)",
                "sql": "SELECT e.economy, round(o.gdp_growth_pct, 1) AS percent "
                "FROM lakehouse.gld_economies.fct_outlook_year o "
                "JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
                f"WHERE e.kind = 'country' AND o.year = {_NEXT_YEAR} AND o.gdp_growth_pct IS NOT NULL "
                "ORDER BY 2 DESC, 1 LIMIT 20",
                "chart": {"type": "bar", "x": "economy", "y": ["percent"]},
                "position": {"x": 0, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "Public debt, with forecasts (% of GDP)",
                "sql": "SELECT make_date(o.year, 12, 31) AS year_end, e.economy, "
                "round(o.public_debt_pct_gdp) AS percent FROM lakehouse.gld_economies.fct_outlook_year o "
                "JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
                "WHERE o.economy_code IN ('USA', 'EURO', 'JPN', 'GBR', 'ITA') AND o.public_debt_pct_gdp IS NOT NULL "
                "ORDER BY 1, 2",
                "chart": {"type": "line", "x": "year_end", "y": ["percent"], "series": "economy"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "What the OECD expects next year (%, budget and debt in % of GDP)",
                "sql": "SELECT round(o.gdp_growth_pct, 1) AS growth, round(o.inflation_pct, 1) AS inflation, "
                "round(o.unemployment_pct, 1) AS unemployment, round(o.budget_balance_pct_gdp, 1) AS budget, "
                "round(o.public_debt_pct_gdp) AS debt, round(o.long_rate_pct, 1) AS ten_year_rate, e.economy "
                "FROM lakehouse.gld_economies.fct_outlook_year o "
                "JOIN lakehouse.gld_economies.dim_economy e USING (economy_code) "
                f"WHERE o.year = {_NEXT_YEAR} AND o.gdp_growth_pct IS NOT NULL ORDER BY e.kind DESC, e.economy",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 21, "w": 12, "h": 7},
            },
        ],
    },
    "storms-and-earthquakes": {
        "title": "Storms and earthquakes",
        "pipeline": "hazards_medallion",
        "description": "Storms in the USA with their deaths and damage since 1996, and earthquakes worldwide (needs "
        "the hazards_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Deaths, 12 months",
                "sql": f"SELECT storm_deaths_12m AS deaths {_HAZARDS_NOW}",
                "chart": {"type": "kpi", "y": ["deaths"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Damage, 12 months (bn $)",
                "sql": f"SELECT round(storm_damage_12m_usd / 1e9, 1) AS billion {_HAZARDS_NOW}",
                "chart": {"type": "kpi", "y": ["billion"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Tornadoes, 12 months",
                "sql": f"SELECT tornadoes_12m AS tornadoes {_HAZARDS_NOW}",
                "chart": {"type": "kpi", "y": ["tornadoes"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest month of storms",
                "sql": f"SELECT strftime(month_end, '%b %Y') AS month {_HAZARDS_NOW}",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Damage by state in the last ten years (billion USD)",
                "sql": f"SELECT state_code, round(sum(damage_usd) / 1e9, 1) AS billion {_TEN_YEARS_OF_STORMS} "
                "AND state_code > '99' GROUP BY 1 ORDER BY 2 DESC NULLS LAST",  # numbers are sea areas
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["billion"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Strong earthquakes in the last twelve months (magnitude)",
                "sql": "SELECT e.place || ', ' || e.day AS earthquake, e.latitude, e.longitude, e.magnitude "
                "FROM lakehouse.gld_hazards.fct_earthquake e WHERE e.magnitude >= 6 "
                "AND e.day > (SELECT max(day) FROM lakehouse.gld_hazards.fct_earthquake) - INTERVAL 1 YEAR ORDER BY 4",
                "chart": {"type": "map", "places": "points", "x": "earthquake", "y": ["magnitude"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Damage in twelve months (billion USD of that time)",
                "sql": "SELECT month_end, round(storm_damage_12m_usd / 1e9, 1) AS billion "
                "FROM lakehouse.gld_hazards.fct_twelve_months WHERE storm_damage_12m_usd IS NOT NULL ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["billion"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 5},
            },
            {
                "title": "Tornadoes in twelve months",
                "sql": "SELECT month_end, tornadoes_12m AS tornadoes FROM lakehouse.gld_hazards.fct_twelve_months "
                "WHERE tornadoes_12m IS NOT NULL ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["tornadoes"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 5},
            },
            {
                "title": "What kills most (deaths in the last ten years)",
                "sql": f"SELECT kind, sum(deaths) AS deaths {_TEN_YEARS_OF_STORMS} GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "kind", "y": ["deaths"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 5},
            },
            {
                "title": "What costs most (billion USD in the last ten years)",
                "sql": f"SELECT kind, round(sum(damage_usd) / 1e9, 1) AS billion {_TEN_YEARS_OF_STORMS} "
                "GROUP BY 1 ORDER BY 2 DESC NULLS LAST",
                "chart": {"type": "bar", "x": "kind", "y": ["billion"]},
                "position": {"x": 6, "y": 14, "w": 6, "h": 5},
            },
            {
                "title": "The deadliest storms since 1996",
                "sql": "SELECT min(s.day) AS began, sum(s.deaths) AS deaths, "
                "round(sum(s.damage_usd) / 1e6) AS million_dollars, mode(s.kind) AS kind, "
                "arg_max(d.place, s.deaths) AS worst_place FROM lakehouse.gld_hazards.fct_severe_storm s "
                "JOIN lakehouse.gld_hazards.dim_place d USING (place_code) GROUP BY s.episode_id "
                "ORDER BY 2 DESC LIMIT 15",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 19, "w": 12, "h": 6},
            },
            {
                "title": "The strongest earthquakes since 1996",
                "sql": "SELECT day, magnitude, depth_km, place FROM lakehouse.gld_hazards.fct_earthquake "
                "ORDER BY magnitude DESC, day DESC LIMIT 15",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 25, "w": 12, "h": 6},
            },
        ],
    },
    "us-counties": {
        "title": "US counties",
        "pipeline": "us_counties_medallion",
        "description": "Where people move, what they earn and what houses cost, by state and county (needs the "
        "us_counties_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "People in the USA (million)",
                "sql": f"SELECT round(sum(population) / 1e6, 1) AS million {_STATES_PEOPLE}",
                "chart": {"type": "kpi", "y": ["million"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Income per person (USD)",
                "sql": f"SELECT round(sum(income_usd) / sum(population)) AS usd {_STATES_INCOME}",
                "chart": {"type": "kpi", "y": ["usd"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Counties losing people (%)",
                "sql": "SELECT round(100.0 * count(*) FILTER (population_change_pct < 0) / count(*)) AS percent "
                f"FROM lakehouse.gld_us_counties.fct_county_year WHERE year = {_YEAR_OF_PEOPLE} "
                "AND population_change_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest count of people",
                "sql": f"SELECT 'Jul ' || {_YEAR_OF_PEOPLE} AS month",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Income per person by state (USD)",
                "sql": f"SELECT state_code, income_per_person_usd AS usd {_STATES_INCOME} ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["usd"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Moved in from other states (for each 1,000 people)",
                "sql": "SELECT state_code, round(1000.0 * moved_within_usa / population, 1) AS moved_in "
                f"{_STATES_PEOPLE} ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["moved_in"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Where Americans move to (people in a year)",
                "sql": f"SELECT d.place, y.moved_within_usa AS people {_COUNTIES_PEOPLE} ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "place", "y": ["people"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 6},
            },
            {
                "title": "Where they move away from (people in a year)",
                "sql": f"SELECT d.place, -y.moved_within_usa AS people {_COUNTIES_PEOPLE} ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "place", "y": ["people"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 6},
            },
            {
                "title": "The highest incomes, counties with 50,000 people or more",
                "sql": "SELECT y.income_per_person_usd AS usd, y.income_vs_usa_pct AS vs_usa_pct, d.place "
                "FROM lakehouse.gld_us_counties.fct_county_year y "
                "JOIN lakehouse.gld_us_counties.dim_county d USING (county_code) "
                f"WHERE y.year = {_YEAR_OF_INCOME} AND y.population >= 50000 ORDER BY 1 DESC LIMIT 15",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "House prices up most in five years, 100,000 people or more",
                "sql": "SELECT y.house_price_change_5y_pct AS five_years_pct, y.house_price_change_pct AS year_pct, "
                "d.place "
                "FROM lakehouse.gld_us_counties.fct_county_year y "
                "JOIN lakehouse.gld_us_counties.dim_county d USING (county_code) "
                "WHERE y.year = (SELECT max(year) FROM lakehouse.gld_us_counties.fct_county_year "
                "WHERE house_price_index IS NOT NULL) AND y.population >= 100000 "
                "ORDER BY 1 DESC NULLS LAST LIMIT 15",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 6},
            },
        ],
    },
    "emissions": {
        "title": "Emissions of countries",
        "pipeline": "emissions_medallion",
        "description": "Who emits how much CO2, from what and for whom, since 1750 (needs the emissions_medallion "
        "pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "World (billion tonnes)",
                "sql": f"SELECT round(co2_tonnes / 1e9, 1) AS billion_tonnes {_EMISSIONS_WORLD}",
                "chart": {"type": "kpi", "y": ["billion_tonnes"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Change in a year (%)",
                "sql": f"SELECT round(co2_change_pct, 1) AS percent {_EMISSIONS_WORLD}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Per person (tonnes)",
                "sql": f"SELECT round(co2_per_person_tonnes, 1) AS tonnes {_EMISSIONS_WORLD}",
                "chart": {"type": "kpi", "y": ["tonnes"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest year",
                "sql": f"SELECT strftime(year_end, '%b %Y') AS until {_EMISSIONS_WORLD}",
                "chart": {"type": "kpi", "y": ["until"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "CO2 per person in the newest year (tonnes)",
                "sql": f"SELECT a.country_code, y.co2_per_person_tonnes AS tonnes {_EMISSIONS_COUNTRIES} "
                f"AND y.year = {_EMISSIONS_YEAR} AND y.co2_per_person_tonnes IS NOT NULL ORDER BY 2 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["tonnes"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 8},
            },
            {
                "title": "CO2 of the world by source (billion tonnes)",
                "sql": "SELECT year, source, round(tonnes / 1e9, 3) AS billion_tonnes FROM (UNPIVOT ("
                "SELECT year, coal_tonnes AS coal, oil_tonnes AS oil, gas_tonnes AS gas, cement_tonnes AS cement, "
                "flaring_tonnes + other_tonnes AS other FROM lakehouse.gld_emissions.fct_area_year "
                "WHERE area_code = 'WORLD' AND year >= 1900) "
                "ON coal, oil, gas, cement, other INTO NAME source VALUE tonnes) ORDER BY 1, 2",
                "chart": {"type": "area", "x": "year", "y": ["billion_tonnes"], "series": "source", "stacked": True},
                "position": {"x": 0, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "The largest five today, since 1950 (billion tonnes)",
                "sql": f"SELECT y.year, a.area_name, round(y.co2_tonnes / 1e9, 2) AS billion_tonnes "
                f"{_EMISSIONS_COUNTRIES} AND y.year >= 1950 AND y.area_code IN (SELECT y.area_code "
                f"{_EMISSIONS_COUNTRIES} AND y.year = {_EMISSIONS_YEAR} ORDER BY y.co2_tonnes DESC NULLS LAST LIMIT 5) "
                "ORDER BY 1, 2",
                "chart": {"type": "line", "x": "year", "y": ["billion_tonnes"], "series": "area_name"},
                "position": {"x": 6, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "Warming caused since 1850 (hundredths of °C)",
                "sql": f"SELECT a.area_name, round(100 * y.warming_celsius, 1) AS hundredths {_EMISSIONS_COUNTRIES} "
                f"AND y.year = {_EMISSIONS_YEAR_OF_GASES} AND y.warming_celsius IS NOT NULL ORDER BY 2 DESC LIMIT 10",
                "chart": {"type": "bar", "x": "area_name", "y": ["hundredths"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "CO2 imported with goods (million tonnes)",
                "sql": "SELECT a.area_name, round((y.consumption_tonnes - y.co2_tonnes) / 1e6) AS million_tonnes "
                f"{_EMISSIONS_COUNTRIES} AND y.year = {_EMISSIONS_YEAR_OF_GASES} "
                "AND y.consumption_tonnes IS NOT NULL ORDER BY 2 DESC LIMIT 10",
                "chart": {"type": "bar", "x": "area_name", "y": ["million_tonnes"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 6},
            },
        ],
    },
    "currencies": {
        "title": "Currencies of the world",
        "pipeline": "currencies_medallion",
        "description": "Which currencies gained and lost, and which are cheap or expensive. Source: Bank for "
        "International Settlements (needs the currencies_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "US dollar, 2020 = 100",
                "sql": f"SELECT round(effective_index, 1) AS index_2020 {_MONEY_USA}",
                "chart": {"type": "kpi", "y": ["index_2020"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "US dollar in a year (%)",
                "sql": f"SELECT round(effective_change_1y_pct, 1) AS percent {_MONEY_USA}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Currencies that lost",
                "sql": f"SELECT count(*) FILTER (r.change_1y_pct < 0) AS in_a_year {_MONEY_NOW}",
                "chart": {"type": "kpi", "y": ["in_a_year"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest month",
                "sql": f"SELECT strftime(month_end, '%b %Y') AS until {_MONEY_USA}",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Gained or lost against the US dollar in a year (%)",
                "sql": "SELECT c.country_code, r.change_1y_pct AS percent "
                f"{_MONEY_NOW} AND r.change_1y_pct IS NOT NULL ORDER BY 2",
                "chart": {"type": "map", "x": "country_code", "y": ["percent"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 8},
            },
            {
                "title": "Lost the most in a year (%)",
                "sql": "SELECT DISTINCT d.currency_name AS currency, r.change_1y_pct AS percent "
                f"{_MONEY_NOW} AND r.change_1y_pct IS NOT NULL ORDER BY 2 LIMIT 12",
                "chart": {"type": "bar", "x": "currency", "y": ["percent"]},
                "position": {"x": 0, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "Gained the most in a year (%)",
                "sql": "SELECT DISTINCT d.currency_name AS currency, r.change_1y_pct AS percent "
                f"{_MONEY_NOW} AND r.change_1y_pct IS NOT NULL ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "currency", "y": ["percent"]},
                "position": {"x": 6, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "Expensive or cheap after inflation (2020 = 100)",
                "sql": "SELECT m.month, d.country_name, m.real_index "
                "FROM lakehouse.gld_currencies.fct_country_month m "
                "JOIN lakehouse.gld_currencies.dim_country d USING (country_code) "
                "WHERE m.country_code IN ('USA', 'EMU', 'JPN', 'CHN', 'GBR') ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month", "y": ["real_index"], "series": "country_name"},
                "position": {"x": 0, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "Compared with their own ten years, after inflation (%)",
                "sql": "SELECT d.country_name, m.real_vs_10y_pct AS percent "
                "FROM lakehouse.gld_currencies.fct_country_month m "
                "JOIN lakehouse.gld_currencies.dim_country d USING (country_code) "
                "WHERE m.month = (SELECT max(month) FROM lakehouse.gld_currencies.fct_country_month "
                "WHERE real_vs_10y_pct IS NOT NULL) AND m.real_vs_10y_pct IS NOT NULL ORDER BY 2 DESC",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 6},
            },
        ],
    },
    "credit": {
        "title": "What countries owe",
        "pipeline": "credit_medallion",
        "description": "Debt of households, companies and governments, and what it costs. Source: Bank for "
        "International Settlements (needs the credit_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Newest quarter",
                "sql": "SELECT 'Q' || quarter(max(quarter_end)) || ' ' || year(max(quarter_end)) AS quarter "
                "FROM lakehouse.gld_credit.fct_country_quarter",
                "chart": {"type": "kpi", "y": ["quarter"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "All debt (trillion $)",
                "sql": f"SELECT round(total_usd_bn / 1000) AS trillions {_CREDIT_ALL}",
                "chart": {"type": "kpi", "y": ["trillions"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "All debt (% of GDP)",
                "sql": f"SELECT round(total_pct_gdp, 1) AS percent {_CREDIT_ALL}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "The same 5 years ago (%)",
                "sql": "SELECT round(total_pct_gdp, 1) AS percent FROM lakehouse.gld_credit.fct_country_quarter "
                "WHERE country_code = 'ALL' AND quarter_start = (SELECT max(quarter_start) - INTERVAL 5 YEAR "
                "FROM lakehouse.gld_credit.fct_country_quarter)",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Debt of households and companies (% of GDP)",
                "sql": f"SELECT d.country_code, f.private_pct_gdp AS percent {_CREDIT_NOW} ORDER BY 2 DESC",
                "chart": {"type": "map", "x": "country_code", "y": ["percent"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 8},
            },
            {
                "title": "Households that owe the most (% of GDP)",
                "sql": f"SELECT d.country_name AS country, f.households_pct_gdp AS percent {_CREDIT_NOW} "
                "AND f.households_pct_gdp IS NOT NULL ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country", "y": ["percent"]},
                "position": {"x": 0, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "Governments that owe the most (% of GDP)",
                "sql": f"SELECT d.country_name AS country, f.government_pct_gdp AS percent {_CREDIT_NOW} "
                "AND f.government_pct_gdp IS NOT NULL ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country", "y": ["percent"]},
                "position": {"x": 6, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "Debt of households and companies since 2000 (% of GDP)",
                "sql": "SELECT f.quarter_end, d.country_name, f.private_pct_gdp AS percent "
                "FROM lakehouse.gld_credit.fct_country_quarter f JOIN lakehouse.gld_credit.dim_country d "
                "USING (country_code) WHERE f.country_code IN ('USA', 'EMU', 'JPN', 'CHN', 'GBR') "
                "AND f.quarter_end >= '2000-01-01' AND f.private_pct_gdp IS NOT NULL ORDER BY 1, 2",
                "chart": {"type": "line", "x": "quarter_end", "y": ["percent"], "series": "country_name"},
                "position": {"x": 0, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "Above or below the long trend (credit gap)",
                "sql": f"SELECT d.country_name AS country, round(f.gap_pp, 1) AS points {_CREDIT_NOW} "
                "AND f.gap_pp IS NOT NULL ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country", "y": ["points"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "What debt costs households and companies",
                "sql": "SELECT d.country_name AS country, round(f.private_service_pct, 1) AS pct_of_income, "
                "round(f.private_service_pct - a.average, 1) AS above_own_average "
                f"{_CREDIT_NOW.replace(' WHERE', _CREDIT_AVERAGE)} "
                "AND f.private_service_pct IS NOT NULL ORDER BY 3 DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 22, "w": 6, "h": 6},
            },
            {
                "title": "Private debt rose the most in five years (points)",
                "sql": f"SELECT d.country_name AS country, f.private_change_5y_pp AS points {_CREDIT_NOW} "
                "AND f.private_change_5y_pp IS NOT NULL ORDER BY 2 DESC",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 22, "w": 6, "h": 6},
            },
        ],
    },
    "flights": {
        "title": "US flights",
        "pipeline": "flights_medallion",
        "description": "Which airlines, airports and routes are late, when and why, in the newest month. Source: US "
        "Bureau of Transportation Statistics (needs the flights_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Newest month",
                "sql": f"SELECT strftime(month, '%b %Y') AS month {_FLIGHTS_NOW.format('fct_month')}",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Flights",
                "sql": f"SELECT flights {_FLIGHTS_NOW.format('fct_month')}",
                "chart": {"type": "kpi", "y": ["flights"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "On time (%)",
                "sql": f"SELECT round(on_time_pct, 1) AS percent {_FLIGHTS_NOW.format('fct_month')}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Cancelled (%)",
                "sql": f"SELECT round(cancelled_pct, 1) AS percent {_FLIGHTS_NOW.format('fct_month')}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Not on time by airport of departure (%), airports with 1,000 flights or more",
                "sql": "SELECT d.airport_code || ' ' || d.city AS airport, d.latitude, d.longitude, "
                f"round(100 - f.on_time_pct, 1) AS not_on_time_pct {_FLIGHTS_AIRPORT} "
                "AND f.flights >= 1000 AND d.latitude IS NOT NULL ORDER BY 1",
                "chart": {"type": "map", "places": "points", "x": "airport", "y": ["not_on_time_pct"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 8},
            },
            {
                "title": "Airlines: arrived on time (%)",
                "sql": f"SELECT d.airline_name AS airline, f.on_time_pct {_FLIGHTS_AIRLINE} ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "airline", "y": ["on_time_pct"]},
                "position": {"x": 0, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "Airlines: cancelled flights (%)",
                "sql": f"SELECT d.airline_name AS airline, f.cancelled_pct {_FLIGHTS_AIRLINE} ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "airline", "y": ["cancelled_pct"]},
                "position": {"x": 6, "y": 10, "w": 6, "h": 6},
            },
            {
                "title": "On time by hour of the planned departure (%)",
                "sql": "SELECT departure_hour AS hour, "
                "round(100.0 * count(*) FILTER (is_on_time) / count(*), 1) AS percent "
                f"{_FLIGHTS_NOW.format('fct_flight')} GROUP BY 1 HAVING count(*) >= 30 ORDER BY 1",
                "chart": {"type": "bar", "x": "hour", "y": ["percent"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "Why flights were late (million minutes)",
                "sql": "SELECT month, round(airline_delay_min / 1e6, 2) AS airline, "
                "round(late_aircraft_delay_min / 1e6, 2) AS aircraft_came_late, "
                "round(air_traffic_delay_min / 1e6, 2) AS air_traffic, round(weather_delay_min / 1e6, 2) AS weather "
                "FROM lakehouse.gld_flights.fct_month ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "month",
                    "y": ["airline", "aircraft_came_late", "air_traffic", "weather"],
                    "stacked": True,
                },
                "position": {"x": 6, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "Flights on time by day (%)",
                "sql": "SELECT flight_date, on_time_pct FROM lakehouse.gld_flights.fct_day ORDER BY 1",
                "chart": {"type": "line", "x": "flight_date", "y": ["on_time_pct"]},
                "position": {"x": 0, "y": 22, "w": 12, "h": 6},
            },
            {
                "title": "Routes that are late the most often",
                "sql": "SELECT f.origin_code || ' - ' || f.destination_code AS route, d.airline_name AS airline, "
                f"f.flights, f.on_time_pct {_FLIGHTS_AIRLINE.replace('fct_airline_month', 'fct_route_month')} "
                "AND f.flights >= 50 ORDER BY 4 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 28, "w": 12, "h": 6},
            },
        ],
    },
    "small-business-loans": {
        "title": "US small business loans",
        "pipeline": "loans_medallion",
        "description": "Who pays back and who fails: loans that the US government backed since 1991. Source: US Small "
        "Business Administration (needs the loans_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Newest fiscal year",
                "sql": f"SELECT 'FY ' || max(fiscal_year) AS year FROM {_LOANS}.fct_year",
                "chart": {"type": "kpi", "y": ["year"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Loans approved",
                "sql": f"SELECT sum(loans) AS loans {_LOANS_NOW}",
                "chart": {"type": "kpi", "y": ["loans"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Billion USD",
                "sql": f"SELECT round(sum(amount_usd) / 1e9, 1) AS billion_usd {_LOANS_NOW}",
                "chart": {"type": "kpi", "y": ["billion_usd"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Average rate, 7(a) (%)",
                "sql": f"SELECT round(max(avg_interest_rate_pct), 1) AS percent {_LOANS_NOW}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Loans that failed within three years, by fiscal year of the approval (%)",
                "sql": "SELECT fiscal_year::VARCHAR AS fiscal_year, "
                "max(charged_off_pct) FILTER (program = '7a') AS bank_loans_7a, "
                "max(charged_off_pct) FILTER (program = '504') AS building_loans_504 "
                f"FROM {_LOANS}.fct_age WHERE years_after_approval = 3 GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "fiscal_year", "y": ["bank_loans_7a", "building_loans_504"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 6},
            },
            {
                "title": "Loans that failed by sector, since 1991 (%)",
                "sql": f"SELECT i.sector, {_LOANS_FAILED} FROM {_LOANS}.fct_industry_year f "
                f"JOIN {_LOANS}.dim_industry i USING (industry_code) "
                "GROUP BY 1 HAVING sum(f.loans) >= 100 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "sector", "y": ["failed_pct"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Loans that failed by state, since 1991 (%)",
                "sql": f"SELECT f.state_code, {_LOANS_FAILED} FROM {_LOANS}.fct_state_year f GROUP BY 1 ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["failed_pct"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Loans approved by fiscal year (billion USD)",
                "sql": "SELECT fiscal_year::VARCHAR AS fiscal_year, "
                "round(sum(amount_usd) FILTER (program = '7a') / 1e9, 1) AS bank_loans_7a, "
                "round(sum(amount_usd) FILTER (program = '504') / 1e9, 1) AS building_loans_504 "
                f"FROM {_LOANS}.fct_year GROUP BY 1 ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "fiscal_year",
                    "y": ["bank_loans_7a", "building_loans_504"],
                    "stacked": True,
                },
                "position": {"x": 0, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "Average interest rate of a 7(a) loan (%)",
                "sql": "SELECT fiscal_year::VARCHAR AS fiscal_year, avg_interest_rate_pct AS percent "
                f"FROM {_LOANS}.fct_year WHERE program = '7a' AND fiscal_year >= 2009 ORDER BY 1",
                "chart": {"type": "line", "x": "fiscal_year", "y": ["percent"]},
                "position": {"x": 6, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "Lenders with the most loans in the newest fiscal year",
                "sql": "SELECT l.lender_name AS lender, sum(f.loans) AS loans, "
                f"round(sum(f.amount_usd) / 1e6) AS million_usd FROM {_LOANS}.fct_lender_year f "
                f"JOIN {_LOANS}.dim_lender l USING (lender_id) WHERE f.fiscal_year = "
                f"(SELECT max(fiscal_year) FROM {_LOANS}.fct_year) GROUP BY 1 ORDER BY 2 DESC LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 21, "w": 6, "h": 7},
            },
            {
                "title": "Franchises whose loans failed the most often",
                "sql": "SELECT franchise, loans, charged_off_pct AS failed_pct, first_year, last_year "
                f"FROM {_LOANS}.fct_franchise WHERE paid_out >= 100 ORDER BY 3 DESC LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 21, "w": 6, "h": 7},
            },
        ],
    },
    "medicare": {
        "title": "Medicare and Medicaid",
        "pipeline": "medicare_medallion",
        "description": "What the health insurance of the US government spends on drugs and care. Drug spending is "
        "before rebates. Source: US Centers for Medicare & Medicaid Services (needs the medicare_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Newest full year",
                "sql": f"SELECT 'Year ' || max(year) AS year FROM {_CARE}.fct_year",
                "chart": {"type": "kpi", "y": ["year"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "People with Medicare (million)",
                "sql": f"SELECT round(people / 1e6, 1) AS million {_CARE_NOW}",
                "chart": {"type": "kpi", "y": ["million"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "In a private plan (%)",
                "sql": f"SELECT round(private_plan_pct, 1) AS percent {_CARE_NOW}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Care of a person (USD)",
                "sql": f"SELECT round(per_person_usd) AS usd {_CARE_NOW}",
                "chart": {"type": "kpi", "y": ["usd"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Drugs that Medicare spent the most on, newest year of Part D (billion USD)",
                "sql": f"SELECT d.drug, round(f.spending_usd / 1e9, 1) AS billion_usd FROM {_CARE}.fct_drug_recent f "
                f"JOIN {_CARE}.dim_drug d USING (drug_id) WHERE f.year = "
                f"(SELECT max(year) FROM {_CARE}.fct_drug_recent WHERE is_whole_year) "
                "ORDER BY f.spending_usd DESC LIMIT 15",
                "chart": {"type": "bar", "x": "drug", "y": ["billion_usd"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 6},
            },
            {
                "title": "Care of a person at the same prices, by state (USD)",
                "sql": f"SELECT state_code, round(per_person_same_price_usd) AS usd FROM {_CARE}.fct_state_year "
                f"WHERE age_group = 'All' AND year = (SELECT max(year) FROM {_CARE}.fct_year) ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["usd"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "What Medicare pays for (billion USD)",
                "sql": f"SELECT service, round(payments_usd / 1e9, 1) AS billion_usd FROM {_CARE}.fct_service_year "
                f"WHERE year = (SELECT max(year) FROM {_CARE}.fct_year) ORDER BY payments_usd DESC LIMIT 12",
                "chart": {"type": "bar", "x": "service", "y": ["billion_usd"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Spending on drugs by program (billion USD)",
                "sql": "SELECT year::VARCHAR AS year, "
                "round(sum(spending_usd) FILTER (program = 'Medicare Part D') / 1e9, 1) AS medicare_pharmacy, "
                "round(sum(spending_usd) FILTER (program = 'Medicare Part B') / 1e9, 1) AS medicare_doctor, "
                "round(sum(spending_usd) FILTER (program = 'Medicaid') / 1e9, 1) AS medicaid "
                f"FROM {_CARE}.fct_program_year GROUP BY 1 ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "year",
                    "y": ["medicare_pharmacy", "medicare_doctor", "medicaid"],
                    "stacked": True,
                },
                "position": {"x": 0, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "People in private Medicare plans (%)",
                "sql": "SELECT year::VARCHAR AS year, round(private_plan_pct, 1) AS percent "
                f"FROM {_CARE}.fct_year WHERE age_group = 'All' ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["percent"]},
                "position": {"x": 6, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "Large drugs of Part D whose price rose the most",
                "sql": "SELECT d.drug, round(f.unit_price_change_pct, 1) AS price_change_pct, "
                f"round(f.spending_usd / 1e6) AS million_usd, f.people FROM {_CARE}.fct_drug_year f "
                f"JOIN {_CARE}.dim_drug d USING (drug_id) WHERE f.program = 'Medicare Part D' AND f.year = "
                f"(SELECT max(year) FROM {_CARE}.fct_drug_year) AND f.spending_usd >= 1e8 AND NOT f.is_mixed "
                "AND NOT f.is_price_doubtful AND f.unit_price_change_pct > 0 ORDER BY 3 DESC LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 21, "w": 6, "h": 7},
            },
            {
                "title": "Counties with the most expensive care",
                "sql": "SELECT county, state_code, people, round(per_person_same_price_usd) AS usd, "
                f"round(emergency_visits_per_1000) AS emergency_visits FROM {_CARE}.fct_county_year "
                f"WHERE year = (SELECT max(year) FROM {_CARE}.fct_year) AND people_original >= 10000 "
                "ORDER BY 4 DESC LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 21, "w": 6, "h": 7},
            },
        ],
    },
    "elections": {
        "title": "Money in US elections",
        "pipeline": "elections_medallion",
        "description": "Who raises and spends the money in campaigns for Congress and President, in the last "
        "cycle that is over. A cycle is two years. Payments in single races arrive months later than the totals. "
        "Source: US Federal Election Commission (needs the elections_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Newest finished cycle",
                "sql": f"SELECT 'Year ' || cycle AS cycle FROM {_VOTE}.fct_cycle WHERE {_VOTE_NOW}",
                "chart": {"type": "kpi", "y": ["cycle"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Campaigns raised (bn USD)",
                "sql": f"SELECT round(receipts_usd / 1e9, 2) AS billion FROM {_VOTE}.fct_cycle WHERE {_VOTE_NOW}",
                "chart": {"type": "kpi", "y": ["billion"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Outside groups (bn USD)",
                "sql": f"SELECT round(outside_usd / 1e9, 2) AS billion FROM {_VOTE}.fct_cycle WHERE {_VOTE_NOW}",
                "chart": {"type": "kpi", "y": ["billion"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Candidates who ran",
                "sql": f"SELECT candidates_running AS candidates FROM {_VOTE}.fct_cycle WHERE {_VOTE_NOW}",
                "chart": {"type": "kpi", "y": ["candidates"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Raised by campaigns, by cycle (billion USD)",
                "sql": "SELECT cycle::VARCHAR AS cycle, "
                "round(sum(receipts_usd) FILTER (party_group = 'Democratic') / 1e9, 2) AS democratic, "
                "round(sum(receipts_usd) FILTER (party_group = 'Republican') / 1e9, 2) AS republican, "
                "round(sum(receipts_usd) FILTER (party_group = 'Other') / 1e9, 2) AS other "
                f"FROM {_VOTE}.fct_party_cycle GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "cycle", "y": ["democratic", "republican", "other"], "stacked": True},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Outside spending, by cycle (billion USD)",
                "sql": "SELECT cycle::VARCHAR AS cycle, "
                "round(sum(outside_usd) FILTER (kind = 'super PAC') / 1e9, 2) AS super_pacs, "
                "round(sum(outside_usd) FILTER (kind = 'hybrid PAC') / 1e9, 2) AS hybrid_pacs, "
                "round(sum(outside_usd) FILTER (kind = 'party') / 1e9, 2) AS parties, "
                "round(sum(outside_usd) FILTER (kind NOT IN ('super PAC', 'hybrid PAC', 'party')) / 1e9, 2) AS others "
                f"FROM {_VOTE}.fct_committee_cycle WHERE NOT is_made_up GROUP BY 1 ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "cycle",
                    "y": ["super_pacs", "hybrid_pacs", "parties", "others"],
                    "stacked": True,
                },
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Money in races for Congress, by state (million USD)",
                "sql": f"SELECT state_code, round(sum(total_usd) / 1e6, 1) AS million_usd FROM {_VOTE}.fct_race_cycle "
                f"WHERE office <> 'President' AND {_VOTE_NOW} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["million_usd"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Most expensive races for Congress (million USD)",
                "sql": "SELECT race, round(coalesce(spending_usd, 0) / 1e6, 1) AS campaigns, "
                "round((outside_for_usd + outside_against_usd) / 1e6, 1) AS outside_groups "
                f"FROM {_VOTE}.fct_race_cycle WHERE office <> 'President' AND {_VOTE_NOW} "
                "ORDER BY total_usd DESC LIMIT 12",
                "chart": {"type": "bar", "x": "race", "y": ["campaigns", "outside_groups"], "stacked": True},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Outside groups that spent the most",
                "sql": "SELECT left(committee, 34) AS committee, round(outside_usd / 1e6, 1) AS million_usd, kind "
                f"FROM {_VOTE}.fct_committee_cycle WHERE outside_usd > 0 AND NOT is_made_up AND {_VOTE_NOW} "
                "ORDER BY outside_usd DESC LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Candidates who raised the most",
                "sql": "SELECT candidate, round(receipts_usd / 1e6, 1) AS million_usd, "
                "round(100 * own_money_usd / nullif(receipts_usd, 0)) AS own_pct, "
                "concat_ws(' ', office, state_code) AS office "
                f"FROM {_VOTE}.fct_candidate_cycle WHERE is_main AND is_running AND {_VOTE_NOW} "
                "ORDER BY receipts_usd DESC NULLS LAST LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 7},
            },
        ],
    },
    "road-safety": {
        "title": "Road deaths and recalls",
        "pipeline": "roads_medallion",
        "description": "Who dies on US roads, when and why, in the newest year of the source, and which vehicles are "
        "recalled. Source: US National Highway Traffic Safety Administration (needs the roads_medallion pipeline, "
        "and us_counties_medallion for the deaths by 100,000 people).",
        "parameters": [],
        "widgets": [
            {
                "title": "Killed on US roads",
                "sql": f"SELECT format('{{:,}} in {{}}', deaths, year) AS deaths "
                f"FROM {_ROADS}.fct_year WHERE {_ROADS_NOW}",
                "chart": {"type": "kpi", "y": ["deaths"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Compared with a year before",
                "sql": "SELECT format('{:+.1f} %', 100.0 * max_by(deaths, year) / max_by(deaths, year, 2)[2] - 100) "
                f"AS change FROM {_ROADS}.fct_year",
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "With a drunk driver (%)",
                "sql": f"SELECT drunk_driver_pct FROM {_ROADS}.fct_year WHERE {_ROADS_NOW}",
                "chart": {"type": "kpi", "y": ["drunk_driver_pct"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Vehicles recalled (million)",
                "sql": "SELECT max_by(round(units / 1e6, 1) || ' in ' || year, year) AS vehicles "
                f"FROM {_ROADS}.fct_recall_year WHERE kind = 'vehicle' AND is_whole",
                "chart": {"type": "kpi", "y": ["vehicles"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Killed on US roads, by year",
                "sql": "SELECT year::VARCHAR AS year, sum(deaths) FILTER (road_user LIKE 'in %') AS in_a_vehicle, "
                "sum(deaths) FILTER (road_user = 'motorcyclist') AS motorcyclists, "
                "sum(deaths) FILTER (road_user = 'pedestrian') AS pedestrians, "
                "sum(deaths) FILTER (road_user IN ('cyclist', 'other person')) AS cyclists_and_others "
                f"FROM {_ROADS}.fct_deaths_year GROUP BY 1 ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "year",
                    "y": ["in_a_vehicle", "motorcyclists", "pedestrians", "cyclists_and_others"],
                    "stacked": True,
                },
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "What was behind the deaths (%)",
                "sql": "SELECT year::VARCHAR AS year, drunk_driver_pct AS drunk_driver, "
                "round(100 * speeding_deaths / deaths, 1) AS speeding, dark_pct AS dark, "
                "round(100 * hit_and_run_deaths / deaths, 1) AS a_driver_left "
                f"FROM {_ROADS}.fct_year ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["drunk_driver", "speeding", "dark", "a_driver_left"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Killed for each 100,000 people, by state",
                "sql": f"SELECT state_code, deaths_per_100k FROM {_ROADS}.fct_state_year WHERE {_ROADS_NOW} ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["deaths_per_100k"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Killed for each 100,000 people, by year",
                "sql": f"SELECT year::VARCHAR AS year, deaths_per_100k FROM {_ROADS}.fct_year ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["deaths_per_100k"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Pedestrians, % of the deaths in each state",
                "sql": "SELECT state_code, round(100 * pedestrian_deaths / deaths, 1) AS pedestrians_pct "
                f"FROM {_ROADS}.fct_state_year WHERE {_ROADS_NOW} ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["pedestrians_pct"]},
                "position": {"x": 0, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Deaths by hour of the day",
                "sql": "SELECT hour, sum(deaths) FILTER (isodow(day) < 6)::BIGINT AS monday_to_friday, "
                "sum(deaths) FILTER (isodow(day) > 5)::BIGINT AS weekend "
                f"FROM {_ROADS}.fct_crash WHERE hour IS NOT NULL AND {_ROADS_NOW} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "hour", "y": ["monday_to_friday", "weekend"], "stacked": True},
                "position": {"x": 6, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Vehicles recalled, by year (million)",
                "sql": f"SELECT year::VARCHAR AS year, round(units / 1e6, 1) AS million FROM {_ROADS}.fct_recall_year "
                "WHERE kind = 'vehicle' ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["million"]},
                "position": {"x": 0, "y": 22, "w": 6, "h": 6},
            },
            {
                "title": "Vehicles recalled in 12 months, by part (million)",
                "sql": f"SELECT component, round(sum(units) / 1e6, 1) AS million FROM {_ROADS}.fct_recall "
                "WHERE kind = 'vehicle' AND reported_on > "
                f"(SELECT max(reported_on) - INTERVAL 1 YEAR FROM {_ROADS}.fct_recall) "
                "GROUP BY 1 ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "component", "y": ["million"]},
                "position": {"x": 6, "y": 22, "w": 6, "h": 6},
            },
            {
                "title": "Largest recalls of the last 12 months",
                "sql": "SELECT recall_id, reported_on, manufacturer, component, units, do_not_drive, defect "
                f"FROM {_ROADS}.fct_recall WHERE reported_on > "
                f"(SELECT max(reported_on) - INTERVAL 1 YEAR FROM {_ROADS}.fct_recall) ORDER BY units DESC LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 28, "w": 12, "h": 7},
            },
        ],
    },
    "air-quality": {
        "title": "Air quality in the USA",
        "pipeline": "air_medallion",
        "description": "Where the air is bad, what is in it and how it changed at stations that measured all the time. "
        "Source: US Environmental Protection Agency (needs the air_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Days of unhealthy air",
                "sql": "SELECT round(100.0 * sum(unhealthy_days) / sum(days), 1) || ' % in ' || year AS share "
                f"FROM {_AIR}.fct_state_year WHERE {_AIR_NOW} GROUP BY year",
                "chart": {"type": "kpi", "y": ["share"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Ozone",
                "sql": _AIR_CHANGE.format("ozone"),
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Fine particles (PM2.5)",
                "sql": _AIR_CHANGE.format("PM2.5"),
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Sulfur dioxide",
                "sql": _AIR_CHANGE.format("SO2"),
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Change at the same stations (%)",
                "sql": "SELECT year::VARCHAR AS year, max(change_pct) FILTER (pollutant = 'ozone') AS ozone, "
                "max(change_pct) FILTER (pollutant = 'PM2.5') AS fine_particles, "
                "max(change_pct) FILTER (pollutant = 'NO2') AS nitrogen_dioxide, "
                "max(change_pct) FILTER (pollutant = 'SO2') AS sulfur_dioxide "
                f"FROM {_AIR}.fct_trend WHERE since = "
                f"(SELECT min(since) FROM {_AIR}.fct_trend WHERE pollutant = 'PM2.5') GROUP BY 1 ORDER BY 1",
                "chart": {
                    "type": "line",
                    "x": "year",
                    "y": ["ozone", "fine_particles", "nitrogen_dioxide", "sulfur_dioxide"],
                },
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Days of unhealthy air, by what was worst (%)",
                "sql": "SELECT year::VARCHAR AS year, "
                "round(100.0 * sum(unhealthy_ozone_days) / sum(days), 2) AS ozone, "
                "round(100.0 * sum(unhealthy_pm25_days) / sum(days), 2) AS fine_particles, "
                "round(100.0 * sum(unhealthy_days - unhealthy_ozone_days - unhealthy_pm25_days) / sum(days), 2) "
                f"AS others FROM {_AIR}.fct_state_year WHERE is_whole GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["ozone", "fine_particles", "others"], "stacked": True},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Fine particles at each station, newest whole year (micrograms per m3, limit 9)",
                "sql": "SELECT s.name || ', ' || s.state_code AS station, s.latitude, s.longitude, "
                f"round(f.level, 1) AS micrograms FROM {_AIR}.fct_station_year f JOIN {_AIR}.dim_station s "
                f"USING (station_id) WHERE f.pollutant = 'PM2.5' AND f.is_complete AND f.{_AIR_NOW} "
                "AND s.latitude IS NOT NULL ORDER BY 1",
                "chart": {"type": "map", "places": "points", "x": "station", "y": ["micrograms"]},
                "position": {"x": 0, "y": 8, "w": 12, "h": 8},
            },
            {
                "title": "Counties with the most days of unhealthy air",
                "sql": "SELECT any_value(s.county) || ', ' || f.state_code AS county, "
                f"any_value(f.unhealthy_days) AS days FROM {_AIR}.fct_county_year f JOIN {_AIR}.dim_station s "
                f"USING (county_code) WHERE f.{_AIR_NOW} GROUP BY f.county_code, f.state_code "
                "ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "county", "y": ["days"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Days of unhealthy air by state (%)",
                "sql": f"SELECT state_code, unhealthy_pct FROM {_AIR}.fct_state_year WHERE {_AIR_NOW} ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["unhealthy_pct"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Worst days of the newest whole year",
                "sql": "SELECT f.day, s.county, s.state_code, f.aqi, f.category, f.main_pollutant, s.name AS station "
                f"FROM {_AIR}.fct_county_day f JOIN {_AIR}.dim_station s USING (station_id) "
                f"WHERE f.{_AIR_NOW} ORDER BY f.aqi DESC, f.day LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 23, "w": 12, "h": 7},
            },
        ],
    },
    "moves-and-incomes": {
        "title": "Moves and incomes in the USA",
        "pipeline": "moves_medallion",
        "description": "Which states and counties win and lose people, who they are, and what they earn, from tax "
        "returns. Source: Internal Revenue Service, Statistics of Income (needs the moves_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Moved to another state",
                "sql": "SELECT format('{:,.1f} million', sum(came_people) / 1e6) AS people "
                f"FROM {_MOVES}.fct_state_year WHERE {_MOVES_NOW}",
                "chart": {"type": "kpi", "y": ["people"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Won the most people",
                "sql": f"SELECT state_code || format(' +{{:,}}', net_people) AS state FROM {_MOVES}.fct_state_year "
                f"WHERE {_MOVES_NOW} ORDER BY net_people DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["state"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Lost the most people",
                "sql": f"SELECT state_code || format(' {{:,}}', net_people) AS state FROM {_MOVES}.fct_state_year "
                f"WHERE {_MOVES_NOW} ORDER BY net_people LIMIT 1",
                "chart": {"type": "kpi", "y": ["state"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest year of moves",
                "sql": f"SELECT (max(year) - 1) || ' to ' || max(year) AS years FROM {_MOVES}.fct_state_year",
                "chart": {"type": "kpi", "y": ["years"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "People won or lost by moves (% of people)",
                "sql": f"SELECT state_code, net_pct FROM {_MOVES}.fct_state_year WHERE {_MOVES_NOW} ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["net_pct"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Income won or lost by moves (billion USD)",
                "sql": "SELECT state_code, round(net_income_usd / 1e9, 1) AS billion_usd "
                f"FROM {_MOVES}.fct_state_year WHERE {_MOVES_NOW} ORDER BY abs(net_income_usd) DESC LIMIT 15",
                "chart": {"type": "bar", "x": "state_code", "y": ["billion_usd"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Most people from one state to another",
                "sql": "SELECT from_state || ' to ' || to_state AS move, people, "
                f"round(income_usd / returns)::BIGINT AS income_per_return FROM {_MOVES}.fct_state_move "
                f"WHERE {_MOVES_NOW} ORDER BY people DESC LIMIT 20",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Counties that grew the most by moves (%)",
                "sql": "SELECT d.county || ', ' || d.state_code AS county, f.net_pct "
                f"FROM {_MOVES}.fct_county_year f JOIN {_MOVES}.dim_county d USING (county_code) "
                f"WHERE f.{_MOVES_NOW} AND f.stayed_people >= 50000 ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "county", "y": ["net_pct"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Balance of the biggest winner by age",
                "sql": f"SELECT age_group, sum(net_people)::BIGINT AS people FROM {_MOVES}.fct_state_group_year "
                f"WHERE {_MOVES_NOW} AND state_code = (SELECT state_code FROM {_MOVES}.fct_state_year "
                f"WHERE {_MOVES_NOW} ORDER BY net_people DESC LIMIT 1) "
                "GROUP BY 1 ORDER BY replace(age_group, 'under', '0')",
                "chart": {"type": "bar", "x": "age_group", "y": ["people"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Tax returns with 200,000 USD or more (%)",
                "sql": "SELECT d.county || ', ' || d.state_code AS county, f.from_200k_pct "
                f"FROM {_MOVES}.fct_county_income_year f JOIN {_MOVES}.dim_county d USING (county_code) "
                f"WHERE f.year = (SELECT max(year) FROM {_MOVES}.fct_county_income_year) AND f.returns >= 10000 "
                "ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "county", "y": ["from_200k_pct"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "colleges": {
        "title": "Colleges in the USA",
        "pipeline": "colleges_medallion",
        "description": "What colleges cost, who finishes, and which degrees pay. Source: US Department of Education, "
        "College Scorecard (needs the colleges_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Undergraduate students",
                "sql": "SELECT format('{:,.1f} million', sum(students) / 1e6) AS students "
                f"FROM {_COLLEGES}.fct_usa_year WHERE {_COLLEGES_NOW}",
                "chart": {"type": "kpi", "y": ["students"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Tuition, public, in state",
                "sql": f"SELECT format('{{:,}} USD', tuition_in_state_usd) AS tuition FROM {_COLLEGES}.fct_usa_year "
                f"WHERE {_COLLEGES_NOW} AND owner = 'public' AND main_degree = 'bachelor'",
                "chart": {"type": "kpi", "y": ["tuition"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Students who finish",
                "sql": f"SELECT round(sum(completion_pct * students) / sum(students), 1) || '%' AS finish "
                f"FROM {_COLLEGES}.fct_usa_year WHERE {_COLLEGES_NOW} AND completion_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["finish"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest year with students",
                "sql": f"SELECT max(year) || ' to ' || (max(year) + 1) AS school_year FROM {_COLLEGES}.fct_usa_year",
                "chart": {"type": "kpi", "y": ["school_year"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Bachelor's degrees that pay the most (USD)",
                "sql": f"SELECT p.program, f.earnings_4y_usd FROM {_COLLEGES}.fct_usa_program f "
                f"JOIN {_COLLEGES}.dim_program p USING (program_code) "
                "WHERE f.degree = 'bachelor' AND f.earners_4y >= 1000 AND f.earnings_4y_usd IS NOT NULL "
                "ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "program", "y": ["earnings_4y_usd"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Bachelor's degrees that pay the least (USD)",
                "sql": f"SELECT p.program, f.earnings_4y_usd FROM {_COLLEGES}.fct_usa_program f "
                f"JOIN {_COLLEGES}.dim_program p USING (program_code) "
                "WHERE f.degree = 'bachelor' AND f.earners_4y >= 1000 AND f.earnings_4y_usd IS NOT NULL "
                "ORDER BY 2, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "program", "y": ["earnings_4y_usd"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Tuition of colleges with bachelor's degrees (USD)",
                "sql": "SELECT year, max(tuition_in_state_usd) FILTER (owner = 'public') AS public_in_state, "
                "max(tuition_out_of_state_usd) FILTER (owner = 'public') AS public_out_of_state, "
                "max(tuition_in_state_usd) FILTER (owner = 'private, not for profit') AS private "
                f"FROM {_COLLEGES}.fct_usa_year WHERE main_degree = 'bachelor' AND tuition_in_state_usd IS NOT NULL "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["public_in_state", "public_out_of_state", "private"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Price of a public college after grants (USD)",
                "sql": f"SELECT state_code, net_price_usd FROM {_COLLEGES}.fct_state_year "
                f"WHERE {_COLLEGES_NOW} AND owner = 'public' ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["net_price_usd"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Debt and earnings of large colleges (USD)",
                "sql": "SELECT d.college, f.earnings_10y_usd, f.median_debt_usd "
                f"FROM {_COLLEGES}.fct_college f JOIN {_COLLEGES}.dim_college d USING (college_id) "
                "WHERE f.earnings_10y_usd IS NOT NULL AND f.median_debt_usd IS NOT NULL "
                "ORDER BY f.students DESC NULLS LAST, 1 LIMIT 300",
                "chart": {"type": "scatter", "x": "earnings_10y_usd", "y": ["median_debt_usd"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Colleges whose students earn the most",
                "sql": "SELECT d.college, d.state_code, f.earnings_10y_usd, f.net_price_usd, f.completion_pct "
                f"FROM {_COLLEGES}.fct_college f JOIN {_COLLEGES}.dim_college d USING (college_id) "
                "WHERE f.main_degree = 'bachelor' AND f.students >= 1000 AND f.earnings_10y_usd IS NOT NULL "
                "ORDER BY 3 DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "us-health": {
        "title": "Health in the USA",
        "pipeline": "health_medallion",
        "description": "Drug overdoses by month, what people die of, and the health of every county. Source: Centers "
        "for Disease Control and Prevention (needs the health_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Overdose deaths in 12 months",
                "sql": f"SELECT format('{{:,}}', deaths) AS deaths FROM {_HEALTH}.fct_usa_overdose_month "
                "WHERE drug = 'any' ORDER BY month_end DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["deaths"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Change in a year",
                "sql": f"SELECT format('{{: .1f}}%', change_pct) AS change FROM {_HEALTH}.fct_usa_overdose_month "
                "WHERE drug = 'any' ORDER BY month_end DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "12 months to",
                "sql": f"SELECT strftime(max(month_end), '%B %Y') AS newest FROM {_HEALTH}.fct_usa_overdose_month",
                "chart": {"type": "kpi", "y": ["newest"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Adults with diabetes",
                "sql": f"SELECT usa_crude_pct || '%' AS diabetes FROM {_HEALTH}.dim_measure WHERE measure = 'diabetes'",
                "chart": {"type": "kpi", "y": ["diabetes"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Overdose deaths in 12 months, by drug found",
                "sql": "SELECT month_end, max(deaths) FILTER (drug = 'any') AS any_drug, "
                "max(deaths) FILTER (drug = 'synthetic_opioids') AS fentanyl_and_similar, "
                "max(deaths) FILTER (drug = 'stimulants') AS methamphetamine_and_similar, "
                "max(deaths) FILTER (drug = 'cocaine') AS cocaine, max(deaths) FILTER (drug = 'heroin') AS heroin "
                f"FROM {_HEALTH}.fct_usa_overdose_month GROUP BY 1 ORDER BY 1",
                "chart": {
                    "type": "line",
                    "x": "month_end",
                    "y": ["any_drug", "fentanyl_and_similar", "methamphetamine_and_similar", "cocaine", "heroin"],
                },
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Overdose deaths, change in a year (%)",
                "sql": f"SELECT state_code, change_pct FROM {_HEALTH}.fct_state_overdose_month "
                f"WHERE drug = 'any' AND state_code <> 'PR' AND month_end = (SELECT max(month_end) "
                f"FROM {_HEALTH}.fct_state_overdose_month) ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["change_pct"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "What people die of (per 100,000 in 12 months)",
                "sql": f"SELECT cause, adjusted_rate FROM {_HEALTH}.fct_usa_death_rate WHERE is_newest "
                "AND breakdown = 'everybody' AND cause NOT IN ('All causes', 'Falls, ages 65 and over') "
                "ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "cause", "y": ["adjusted_rate"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Suicides (per 100,000 in 12 months)",
                "sql": f"SELECT state_code, adjusted_rate FROM {_HEALTH}.fct_state_death_rate "
                "WHERE cause = 'Suicide' AND is_newest ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["adjusted_rate"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Adults in poor health, by county (%)",
                "sql": f"SELECT county_code, pct AS poor_health_pct FROM {_HEALTH}.fct_county_measure "
                "WHERE measure = 'poor_health' ORDER BY 1",
                "chart": {"type": "map", "places": "us_counties", "x": "county_code", "y": ["poor_health_pct"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Large counties: smoking and obesity (% of adults)",
                "sql": "SELECT d.place, max(f.pct) FILTER (f.measure = 'smoking') AS smoking_pct, "
                "max(f.pct) FILTER (f.measure = 'obesity') AS obesity_pct "
                f"FROM {_HEALTH}.fct_county_measure f JOIN {_HEALTH}.dim_county d USING (county_code) "
                "WHERE f.measure IN ('smoking', 'obesity') GROUP BY d.place, d.population "
                "ORDER BY d.population DESC, 1 LIMIT 300",
                "chart": {"type": "scatter", "x": "smoking_pct", "y": ["obesity_pct"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "us-regulations": {
        "title": "Rules of the US government",
        "pipeline": "regulations_medallion",
        "description": "New rules and what is planned, by agency, and executive orders by president. Source: Federal "
        "Register (needs the regulations_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Rules in 12 months",
                "sql": f"SELECT format('{{:,}}', documents_12_months) AS rules FROM {_REGULATIONS}.fct_usa_month "
                "WHERE kind = 'rule' AND is_complete ORDER BY month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["rules"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Against a year before",
                "sql": "SELECT format('{: .1f}%', 100.0 * documents_12_months / lag(documents_12_months, 12) "
                f"OVER (ORDER BY month) - 100) AS change FROM {_REGULATIONS}.fct_usa_month "
                "WHERE kind = 'rule' AND is_complete ORDER BY month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Executive orders this year",
                "sql": f"SELECT sum(executive_orders)::BIGINT AS orders FROM {_REGULATIONS}.fct_president_year "
                f"WHERE year = (SELECT max(year) FROM {_REGULATIONS}.fct_president_year)",
                "chart": {"type": "kpi", "y": ["orders"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest document",
                "sql": f"SELECT strftime(max(published_on), '%d %b %Y') AS newest FROM {_REGULATIONS}.fct_document",
                "chart": {"type": "kpi", "y": ["newest"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Rules and proposed rules in 12 months, since 1995",
                "sql": "SELECT month, max(documents_12_months) FILTER (kind = 'rule') AS rules, "
                "max(documents_12_months) FILTER (kind = 'proposed_rule') AS proposed_rules "
                f"FROM {_REGULATIONS}.fct_usa_month WHERE is_complete AND documents_12_months IS NOT NULL "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["rules", "proposed_rules"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Executive orders by year",
                "sql": f"SELECT year, president, executive_orders FROM {_REGULATIONS}.fct_president_year ORDER BY 1, 2",
                "chart": {
                    "type": "bar",
                    "x": "year",
                    "y": ["executive_orders"],
                    "series": "president",
                    "stacked": True,
                },
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Departments with the most rules, last whole year",
                "sql": f"SELECT f.agency, f.rules, f.proposed_rules FROM {_REGULATIONS}.fct_agency_year f "
                f"JOIN {_REGULATIONS}.dim_agency d USING (agency_id) WHERE d.agency_id = d.department_id "
                f"AND f.year = (SELECT max(year) FROM {_REGULATIONS}.fct_agency_year WHERE is_complete) "
                "ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "agency", "y": ["rules", "proposed_rules"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Newest significant rules",
                "sql": f"SELECT published_on, department, title, effective_on FROM {_REGULATIONS}.fct_document "
                "WHERE kind = 'rule' AND is_significant AND NOT is_correction ORDER BY 1 DESC, 3 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Proposed rules and the last day for comments",
                "sql": "SELECT comments_close_on, department, title, abstract, url "
                f"FROM {_REGULATIONS}.fct_document WHERE kind = 'proposed_rule' AND comments_close_on IS NOT NULL "
                "ORDER BY 1 DESC, 3 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 12, "h": 7},
            },
        ],
    },
    "ai-models": {
        "title": "AI models and data centers",
        "pipeline": "ai_models_medallion",
        "description": "How able open and closed AI models are, what they need, and the data centers behind them. "
        "Source: Epoch AI, CC BY 4.0 (needs the ai_models_medallion pipeline).",
        "parameters": [],
        "widgets": [
            {
                "title": "Best open model",
                "sql": f"SELECT model FROM {_AI}.dim_model WHERE access = 'open' AND rank_in_access = 1 "
                "ORDER BY 1 LIMIT 1",
                "chart": {"type": "kpi", "y": ["model"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Open behind closed",
                "sql": "SELECT format('{:.1f} months', months_behind_closed) AS behind "
                f"FROM {_AI}.fct_frontier_month WHERE access = 'open' ORDER BY month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["behind"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Power of AI data centers",
                "sql": f"SELECT format('{{:.1f}} GW', power_mw / 1000) AS power FROM {_AI}.fct_data_center_month "
                "WHERE NOT is_planned ORDER BY month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["power"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "AI chips in the last quarter",
                "sql": f"SELECT format('{{:.1f}} million', sum(chips) / 1e6) AS chips FROM {_AI}.fct_chip_quarter "
                "GROUP BY quarter HAVING bool_and(is_complete) ORDER BY quarter DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["chips"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "The best open and the best closed model",
                "sql": f"SELECT month, access, capability_index FROM {_AI}.fct_frontier_month ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month", "y": ["capability_index"], "series": "access"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Open models that a single computer can run",
                "sql": "SELECT model, round(capability_index, 1) AS index, "
                "round(parameters / 1e9, 1) AS bn_parameters, "
                f"organization, published_on FROM {_AI}.dim_model "
                "WHERE access = 'open' AND parameters <= 40e9 AND capability_index IS NOT NULL "
                "ORDER BY 2 DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "AI chips by quarter, counted as H100 chips",
                "sql": "SELECT quarter, designer, round(sum(h100_equivalents))::BIGINT AS h100_equivalents "
                f"FROM {_AI}.fct_chip_quarter WHERE quarter NOT IN (SELECT quarter FROM {_AI}.fct_chip_quarter "
                "WHERE NOT is_complete) GROUP BY 1, 2 ORDER BY 1, 2",
                "chart": {
                    "type": "bar",
                    "x": "quarter",
                    "y": ["h100_equivalents"],
                    "series": "designer",
                    "stacked": True,
                },
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Power of AI data centers and plans (MW)",
                "sql": "SELECT month, round(max(power_mw) FILTER (NOT is_planned)) AS working, "
                "round(max(power_mw) FILTER (is_planned)) AS planned "
                f"FROM {_AI}.fct_data_center_month WHERE month >= DATE '2022-01-01' GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["working", "planned"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "AI supercomputers by computing power",
                "sql": "SELECT cluster, latitude, longitude, round(h100_equivalents)::BIGINT AS h100_equivalents "
                f"FROM {_AI}.fct_cluster WHERE latitude IS NOT NULL AND h100_equivalents >= 100 "
                "ORDER BY 4 DESC LIMIT 300",
                "chart": {"type": "map", "places": "points", "x": "cluster", "y": ["h100_equivalents"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Notable models by country",
                "sql": "SELECT year, country, notable_models "
                f"FROM {_AI}.fct_country_year WHERE year >= 2015 AND country_code IN (SELECT country_code "
                f"FROM {_AI}.fct_country_year WHERE year >= 2015 GROUP BY 1 ORDER BY sum(notable_models) DESC LIMIT 5) "
                "ORDER BY 1, 2",
                "chart": {"type": "bar", "x": "year", "y": ["notable_models"], "series": "country"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "The largest data centers for AI",
                "sql": "SELECT data_center, owner, users, country, state_code, round(power_mw) AS power_mw, "
                "round(planned_power_mw) AS planned_power_mw, round(h100_equivalents)::BIGINT AS h100_equivalents, "
                f"round(cost_bn_usd, 1) AS cost_bn_usd FROM {_AI}.dim_data_center WHERE power_mw > 0 "
                "ORDER BY 6 DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 23, "w": 12, "h": 7},
            },
        ],
    },
    "county-profiles": {
        "title": "US county profiles",
        "pipeline": "county_profiles",
        "description": "People, incomes, house prices, moves, air, roads, storms, health care and climate of every US "
        "county together, from the other pipelines (needs county_profiles, which needs us_counties_medallion).",
        "parameters": [],
        "widgets": [
            {
                "title": "Counties",
                "sql": f"SELECT format('{{:,}}', count(*)) AS counties FROM {_PLACES}.dim_county",
                "chart": {"type": "kpi", "y": ["counties"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Figures for each county",
                "sql": f"SELECT count(*) AS figures FROM {_PLACES}.dim_figure",
                "chart": {"type": "kpi", "y": ["figures"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Income in the middle county",
                "sql": f"SELECT format('{{:,.0f}} USD', median) AS income FROM {_PLACES}.dim_figure "
                "WHERE figure = 'income_per_person_usd'",
                "chart": {"type": "kpi", "y": ["income"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Good in everything that is known (0 to 100)",
                "sql": f"{_PLACES_GOOD} SELECT d.place, round(g.score, 1) AS score, g.figures, "
                "p.income_per_person_usd::BIGINT AS income_per_person_usd, p.population::BIGINT AS population "
                f"FROM good g JOIN {_PLACES}.dim_county d USING (county_code) "
                f"JOIN {_PLACES}.fct_county_profile p USING (county_code) "
                "WHERE p.population >= 50000 ORDER BY 2 DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Score of every county (0 to 100)",
                "sql": f"{_PLACES_GOOD} SELECT county_code, round(score, 1) AS score FROM good ORDER BY 1",
                "chart": {"type": "map", "middle": 50, "places": "us_counties", "x": "county_code", "y": ["score"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Income (USD) and road deaths (per 100,000)",
                "sql": "SELECT d.place, p.income_per_person_usd, round(p.road_deaths_per_100k, 1) AS road_deaths "
                f"FROM {_PLACES}.fct_county_profile p JOIN {_PLACES}.dim_county d USING (county_code) "
                "WHERE p.road_deaths_per_100k IS NOT NULL ORDER BY p.population DESC, 1 LIMIT 400",
                "chart": {"type": "scatter", "x": "income_per_person_usd", "y": ["road_deaths"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Large counties most like another one",
                "sql": "SELECT a.place, b.place AS most_like, s.difference "
                f"FROM {_PLACES}.fct_similar_county s JOIN {_PLACES}.dim_county a USING (county_code) "
                f"JOIN {_PLACES}.dim_county b ON b.county_code = s.similar_county "
                f"JOIN {_PLACES}.fct_county_profile p ON p.county_code = a.county_code "
                "WHERE s.place_in_list = 1 ORDER BY p.population DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "What the figures are",
                "sql": "SELECT title, unit, round(median, 1) AS middle_county, year, counties, pipeline "
                f"FROM {_PLACES}.dim_figure ORDER BY topic, title",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 12, "h": 6},
            },
        ],
    },
    "climate": {
        "title": "US climate since 1895",
        "pipeline": "climate_medallion",
        "description": "Temperature, rain and drought of the USA in every month since 1895, by county and state, "
        "against the mean of 1991 to 2020 (needs climate_medallion). Source: NOAA National Centers for Environmental "
        "Information. The country is the 48 states without Alaska and Hawaii.",
        "parameters": [
            {
                "name": "county",
                "label": "County, such as Cook, Illinois",
                "type": "string",
                "default": "Los Angeles, California",
            },
        ],
        "widgets": [
            {
                "title": "This year against normal",
                "sql": "SELECT format('{:+.2f} °C', warmer_by_c) AS difference "
                f"FROM {_CLIMATE}.fct_usa_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["difference"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Rain this year, % of normal",
                "sql": "SELECT format('{:.0f} %', precipitation_pct) AS rain "
                f"FROM {_CLIMATE}.fct_usa_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["rain"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Counties in severe drought now",
                "sql": "SELECT format('{:.0f} %', dry_counties_pct) AS counties "
                f"FROM {_CLIMATE}.fct_usa_month ORDER BY month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["counties"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Warmest whole year",
                "sql": f"SELECT year::VARCHAR AS year FROM {_CLIMATE}.fct_usa_year WHERE warmest_rank = 1 "
                "ORDER BY 1 DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["year"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Each year against the mean of 1991 to 2020 (°C)",
                "sql": "SELECT year, warmer_by_c, CASE WHEN count(*) OVER w = 10 "
                "THEN round(avg(warmer_by_c) OVER w, 2) END "
                f"AS mean_of_10_years FROM {_CLIMATE}.fct_usa_year WHERE is_whole "
                "WINDOW w AS (ORDER BY year ROWS 9 PRECEDING) ORDER BY year",
                "chart": {"type": "line", "x": "year", "y": ["warmer_by_c", "mean_of_10_years"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "How fast it gets warmer since 1970 (°C in ten years)",
                "sql": f"SELECT county_code, warming_c_per_decade FROM {_CLIMATE}.fct_county_climate "
                "WHERE warming_c_per_decade IS NOT NULL ORDER BY 1",
                "chart": {"type": "map", "places": "us_counties", "x": "county_code", "y": ["warming_c_per_decade"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Rain of the last 12 months, % of normal",
                "sql": "SELECT m.county_code, "
                "round(100 * sum(m.precipitation_mm) / any_value(c.normal_precipitation_mm)) AS pct "
                f"FROM {_CLIMATE}.fct_county_month m JOIN {_CLIMATE}.fct_county_climate c USING (county_code) "
                f"WHERE m.month > (SELECT max(month) FROM {_CLIMATE}.fct_usa_month) - INTERVAL 12 MONTH "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "map", "middle": 100, "places": "us_counties", "x": "county_code", "y": ["pct"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Counties in severe drought, mean of each year (%)",
                "sql": f"SELECT year, dry_counties_pct FROM {_CLIMATE}.fct_usa_year ORDER BY year",
                "chart": {"type": "area", "x": "year", "y": ["dry_counties_pct"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Where the drought is worst now (counties by state)",
                "sql": "SELECT state_code, count(*) FILTER (drought_index <= -3) AS dry_counties, "
                "count(*) AS counties, "
                f"round(min(drought_index), 1) AS lowest_index FROM {_CLIMATE}.fct_county_month "
                f"WHERE month = (SELECT max(month) FROM {_CLIMATE}.fct_usa_month) AND drought_index IS NOT NULL "
                "GROUP BY 1 HAVING dry_counties > 0 ORDER BY 2 DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "One county: mean temperature of each year (°C)",
                "sql": f"SELECT year, temperature_c FROM {_CLIMATE}.fct_county_year "
                "WHERE is_whole AND lower(county) = lower($county) ORDER BY year",
                "chart": {"type": "line", "x": "year", "y": ["temperature_c"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "us-jobs": {
        "title": "US businesses and jobs",
        "pipeline": "businesses_medallion",
        "description": "Businesses, jobs and wages by industry in every US county since 2012, and what each is known "
        "for (needs businesses_medallion). Source: US Census Bureau, County Business Patterns. Without self-employed "
        "people, farm workers, railroads and most of the government.",
        "parameters": [
            {"name": "county", "label": "County, such as Cook, Illinois", "type": "string", "default": "Clark, Nevada"},
            {"name": "industry", "label": "Industry, such as Breweries", "type": "string", "default": "Breweries"},
        ],
        "widgets": [
            {
                "title": "Newest year",
                "sql": f"SELECT max(year) AS year FROM {_JOBS}.fct_usa_year",
                "chart": {"type": "kpi", "y": ["year"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Places of business",
                "sql": "SELECT format('{:.2f} million', establishments / 1e6) AS establishments "
                f"FROM {_JOBS}.fct_usa_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["establishments"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Employees",
                "sql": "SELECT format('{:.1f} million ({:+.1f} %)', employees / 1e6, employees_change_pct) "
                "AS employees "
                f"FROM {_JOBS}.fct_usa_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["employees"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Pay for each employee",
                "sql": "SELECT format('{:,.0f} USD', pay_per_employee_usd) AS pay "
                f"FROM {_JOBS}.fct_usa_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["pay"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Pay for each employee by county (USD in a year)",
                "sql": f"SELECT county_code, pay_per_employee_usd FROM {_JOBS}.fct_county_year "
                f"WHERE year = {_JOBS_YEAR} AND employees > 0 ORDER BY 1",
                "chart": {"type": "map", "places": "us_counties", "x": "county_code", "y": ["pay_per_employee_usd"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Jobs compared with five years before (%)",
                "sql": "SELECT n.county_code, round(100.0 * n.employees / b.employees - 100, 1) AS change_pct "
                f"FROM {_JOBS}.fct_county_year n JOIN {_JOBS}.fct_county_year b USING (county_code) "
                f"WHERE n.year = {_JOBS_YEAR} AND b.year = (SELECT max(year) FROM {_JOBS}.fct_usa_year "
                f"WHERE year <= {_JOBS_YEAR} - 5) AND n.employees >= 500 AND b.employees >= 500 ORDER BY 1",
                "chart": {"type": "map", "places": "us_counties", "x": "county_code", "y": ["change_pct"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Jobs by sector (million)",
                "sql": "SELECT sector, round(employees / 1e6, 2) AS employees_mn "
                f"FROM {_JOBS}.fct_usa_sector_year WHERE year = {_JOBS_YEAR} AND employees > 100000 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "sector", "y": ["employees_mn"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "What counties are known for (5,000 jobs or more in the industry)",
                "sql": "SELECT county, industry, employees, times_usa_share, pay_per_employee_usd::BIGINT AS pay_usd "
                f"FROM {_JOBS}.fct_county_industry_year WHERE year = {_JOBS_YEAR} AND employees >= 5000 "
                "ORDER BY times_usa_share DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "What the chosen county is known for",
                "sql": "SELECT industry, employees, jobs_pct, times_usa_share, pay_per_employee_usd::BIGINT AS pay_usd "
                f"FROM {_JOBS}.fct_county_industry_year WHERE year = {_JOBS_YEAR} AND lower(county) = lower($county) "
                "AND employees >= 100 ORDER BY times_usa_share DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "The chosen industry in the whole country: places of business",
                "sql": f"SELECT year, establishments FROM {_JOBS}.fct_usa_industry_year "
                "WHERE lower(industry) = lower($industry) ORDER BY 1",
                "chart": {"type": "area", "x": "year", "y": ["establishments"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "us-homes": {
        "title": "New homes in the USA",
        "pipeline": "homes_medallion",
        "description": "Homes that got a building permit, by county, state and year, and this year so far (needs "
        "homes_medallion). Source: US Census Bureau, Building Permits Survey. Counties without an office for permits "
        "are not in it.",
        "parameters": [
            {"name": "county", "label": "County, such as Cook, Illinois", "type": "string", "default": "Travis, Texas"},
        ],
        "widgets": [
            {
                "title": "This year until",
                "sql": f"SELECT strftime(month_end, '%B %Y') AS until FROM {_HOMES}.fct_usa_this_year",
                "chart": {"type": "kpi", "y": ["until"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "New homes (a year before)",
                "sql": "SELECT format('{:,} ({:+.1f} %)', homes, homes_change_pct) AS homes "
                f"FROM {_HOMES}.fct_usa_this_year",
                "chart": {"type": "kpi", "y": ["homes"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "In buildings of 5 or more",
                "sql": f"SELECT format('{{:.0f}} %', apartments_pct) AS apartments FROM {_HOMES}.fct_usa_this_year",
                "chart": {"type": "kpi", "y": ["apartments"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Cost of a home without land",
                "sql": f"SELECT format('{{:,.0f}} USD', value_per_home_usd) AS cost FROM {_HOMES}.fct_usa_this_year",
                "chart": {"type": "kpi", "y": ["cost"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "New homes in the USA by year (thousand)",
                "sql": "SELECT year, round(single_homes / 1e3, 1) AS houses, round(homes_2_to_4 / 1e3, 1) "
                f"AS two_to_four, round(apartments / 1e3, 1) AS apartments FROM {_HOMES}.fct_usa_year ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "year",
                    "y": ["houses", "two_to_four", "apartments"],
                    "stacked": True,
                },
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "New homes this year by county",
                "sql": f"SELECT county_code, homes FROM {_HOMES}.fct_county_this_year WHERE homes > 0 ORDER BY 1",
                "chart": {"type": "map", "places": "us_counties", "x": "county_code", "y": ["homes"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Counties with the most new homes this year",
                "sql": "SELECT county, homes, homes_change_pct, apartments_pct, value_per_home_usd::BIGINT "
                f"AS cost_per_home_usd FROM {_HOMES}.fct_county_this_year ORDER BY homes DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "New homes this year against the year before by state (%)",
                "sql": f"SELECT state_code, homes_change_pct FROM {_HOMES}.fct_state_this_year ORDER BY 1",
                "chart": {
                    "type": "map",
                    "places": "us_states",
                    "x": "state_code",
                    "y": ["homes_change_pct"],
                    "middle": 0,
                },
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "The chosen county by year",
                "sql": f"SELECT year, single_homes AS houses, homes_2_to_4 AS two_to_four, apartments "
                f"FROM {_HOMES}.fct_county_year WHERE lower(county) = lower($county) ORDER BY 1",
                "chart": {
                    "type": "bar",
                    "x": "year",
                    "y": ["houses", "two_to_four", "apartments"],
                    "stacked": True,
                },
                "position": {"x": 0, "y": 16, "w": 12, "h": 7},
            },
        ],
    },
    "us-nonprofits": {
        "title": "US nonprofits",
        "pipeline": "nonprofits_medallion",
        "description": "Every tax-exempt organization of the USA with its newest revenue and assets (needs "
        "nonprofits_medallion). Source: Internal Revenue Service, Exempt Organizations Business Master File. Money "
        "that one organization gives to another counts for both.",
        "parameters": [
            {"name": "words", "label": "Words in the name", "type": "string", "default": "RED CROSS"},
        ],
        "widgets": [
            {
                "title": "Organizations",
                "sql": "SELECT format('{:.2f} million', count(*) / 1e6) AS organizations "
                f"FROM {_NONPROFITS}.fct_organization",
                "chart": {"type": "kpi", "y": ["organizations"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Revenue in a year",
                "sql": "SELECT format('{:.2f} trillion USD', sum(revenue_usd) / 1e12) AS revenue "
                f"FROM {_NONPROFITS}.fct_organization",
                "chart": {"type": "kpi", "y": ["revenue"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Assets",
                "sql": "SELECT format('{:.2f} trillion USD', sum(assets_usd) / 1e12) AS assets "
                f"FROM {_NONPROFITS}.fct_organization",
                "chart": {"type": "kpi", "y": ["assets"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Private foundations",
                "sql": "SELECT format('{:,}', count(*)) AS foundations "
                f"FROM {_NONPROFITS}.fct_organization WHERE charity_type = 'private foundation'",
                "chart": {"type": "kpi", "y": ["foundations"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Revenue by field (billion USD)",
                "sql": "SELECT field, round(sum(revenue_usd) / 1e9, 1) AS revenue_bn "
                f"FROM {_NONPROFITS}.fct_state_field GROUP BY 1 ORDER BY 2 DESC LIMIT 15",
                "chart": {"type": "bar", "x": "field", "y": ["revenue_bn"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Revenue by state of the head office (billion USD)",
                "sql": "SELECT state_code, round(sum(revenue_usd) / 1e9, 1) AS revenue_bn "
                f"FROM {_NONPROFITS}.fct_state_field GROUP BY 1 ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["revenue_bn"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Largest by revenue",
                "sql": "SELECT name, state_code, field, round(revenue_usd / 1e9, 2) AS revenue_bn, "
                f"round(assets_usd / 1e9, 2) AS assets_bn FROM {_NONPROFITS}.fct_organization "
                "WHERE revenue_usd > 0 ORDER BY revenue_usd DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Largest private foundations by assets",
                "sql": "SELECT name, state_code, round(assets_usd / 1e9, 2) AS assets_bn, recognized_year "
                f"FROM {_NONPROFITS}.fct_organization WHERE charity_type = 'private foundation' AND assets_usd > 0 "
                "ORDER BY assets_usd DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Organizations of today by the year they were recognized",
                "sql": f"SELECT year, sum(organizations)::BIGINT AS organizations FROM {_NONPROFITS}.fct_field_year "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "area", "x": "year", "y": ["organizations"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Organizations with the chosen words",
                "sql": "SELECT name, city, state_code, revenue_usd, assets_usd, tax_year_end "
                f"FROM {_NONPROFITS}.fct_organization WHERE contains(name, upper($words)) "
                "ORDER BY revenue_usd DESC NULLS LAST, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "football": {
        "title": "International football",
        "pipeline": "football_medallion",
        "description": "How strong each men's national team is, who would win today, and how good the forecasts were "
        "(needs football_medallion). Source: Mart Jürisoo and contributors, International football results (CC0). "
        "Goals of players are those in competitions, without friendlies.",
        "parameters": [
            {"name": "team", "label": "Team", "type": "string", "default": "Brazil"},
            {"name": "opponent", "label": "Opponent", "type": "string", "default": "France"},
        ],
        "widgets": [
            {
                "title": "Matches since 1872",
                "sql": f"SELECT format('{{:,}}', count(*)) AS matches FROM {_FOOTBALL}.fct_match",
                "chart": {"type": "kpi", "y": ["matches"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Strongest team today",
                "sql": f"SELECT team FROM {_FOOTBALL}.dim_team WHERE place = 1 ORDER BY team LIMIT 1",
                "chart": {"type": "kpi", "y": ["team"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Forecasts right, last 10 years",
                "sql": "SELECT format('{:.0f}%', sum(forecast_right_pct * matches) / sum(matches)) AS forecast_right "
                f"FROM {_FOOTBALL}.fct_year WHERE year > (SELECT max(year) FROM {_FOOTBALL}.fct_year) - 10",
                "chart": {"type": "kpi", "y": ["forecast_right"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Always naming the first team",
                "sql": "SELECT format('{:.0f}%', sum(first_team_right_pct * matches) / sum(matches)) AS right_too "
                f"FROM {_FOOTBALL}.fct_year WHERE year > (SELECT max(year) FROM {_FOOTBALL}.fct_year) - 10",
                "chart": {"type": "kpi", "y": ["right_too"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Strongest teams today (rating)",
                "sql": f"SELECT team, rating FROM {_FOOTBALL}.dim_team WHERE place <= 20 ORDER BY place, team",
                "chart": {"type": "bar", "x": "team", "y": ["rating"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Strength of each country",
                "sql": "SELECT country_code, max(rating) AS rating "
                f"FROM {_FOOTBALL}.dim_team WHERE place IS NOT NULL AND country_code IS NOT NULL GROUP BY 1 ORDER BY 1",
                "chart": {"type": "map", "places": "countries", "x": "country_code", "y": ["rating"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Who would win today at a neutral place (%)",
                "sql": "SELECT unnest(['1. ' || team || ' wins', '2. Draw', '3. ' || opponent || ' wins']) AS outcome, "
                f"unnest([win_pct, draw_pct, loss_pct]) AS chance FROM {_FOOTBALL}.fct_pair "
                "WHERE team = $team AND opponent = $opponent ORDER BY 1",
                "chart": {"type": "bar", "x": "outcome", "y": ["chance"]},
                "position": {"x": 0, "y": 9, "w": 4, "h": 6},
            },
            {
                "title": "Strength of the two teams at the end of each year",
                "sql": "SELECT year, team, arg_max(rating_after, (date, match_id)) AS rating "
                f"FROM {_FOOTBALL}.fct_team_match WHERE team IN ($team, $opponent) GROUP BY ALL ORDER BY 1, 2",
                "chart": {"type": "line", "x": "year", "y": ["rating"], "series": "team"},
                "position": {"x": 4, "y": 9, "w": 8, "h": 6},
            },
            {
                "title": "Matches of the two teams against each other",
                "sql": "SELECT date, tournament, venue, goals_for, goals_against, result, penalties, win_pct "
                f"FROM {_FOOTBALL}.fct_team_match WHERE team = $team AND opponent = $opponent ORDER BY date DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Greatest surprises at World Cups",
                "sql": "SELECT date, home_team, away_team, home_goals, away_goals, happened_pct "
                f"FROM {_FOOTBALL}.fct_match WHERE kind = 'World Cup' AND happened_pct IS NOT NULL "
                "ORDER BY happened_pct, date LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Most goals in competitions, without friendlies",
                "sql": "SELECT scorer, team, goals, world_cup_goals, penalties, last_goal "
                f"FROM {_FOOTBALL}.fct_scorer ORDER BY goals DESC, scorer LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 22, "w": 6, "h": 7},
            },
            {
                "title": "When it said so many %, how often did it happen? (since 2000)",
                "sql": "SELECT 10 * floor(least(home_win_pct, 99.9) / 10)::INTEGER AS said, "
                "round(avg(home_win_pct), 1) AS forecast, "
                "round(100 * avg((home_goals > away_goals)::INTEGER), 1) AS happened "
                f"FROM {_FOOTBALL}.fct_match WHERE year >= 2000 AND home_goals IS NOT NULL GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "said", "y": ["forecast", "happened"]},
                "position": {"x": 6, "y": 22, "w": 6, "h": 7},
            },
            {
                "title": "Became stronger within a year (rating points)",
                "sql": f"SELECT team, change_1y FROM {_FOOTBALL}.dim_team WHERE change_1y > 0 "
                "ORDER BY change_1y DESC, team LIMIT 15",
                "chart": {"type": "bar", "x": "team", "y": ["change_1y"]},
                "position": {"x": 0, "y": 29, "w": 6, "h": 7},
            },
            {
                "title": "Became weaker within a year (rating points)",
                "sql": f"SELECT team, change_1y FROM {_FOOTBALL}.dim_team WHERE change_1y < 0 "
                "ORDER BY change_1y, team LIMIT 15",
                "chart": {"type": "bar", "x": "team", "y": ["change_1y"]},
                "position": {"x": 6, "y": 29, "w": 6, "h": 7},
            },
        ],
    },
    "conflicts": {
        "title": "War and organized violence",
        "pipeline": "conflicts_medallion",
        "description": "People killed in wars and conflicts since 1989, by country, parties and place (needs "
        "conflicts_medallion). Only direct violence, best estimate. The newest year is preliminary and not complete. "
        "Source: Uppsala Conflict Data Program, CC BY 4.0, doi.org/10.1093/jopres/xjag046.",
        "parameters": [
            {"name": "country", "label": "Country", "type": "string", "default": "Ukraine"},
        ],
        "widgets": [
            {
                "title": "Last full year",
                "sql": f"SELECT {_LAST_FULL_YEAR} AS year",
                "chart": {"type": "kpi", "y": ["year"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "People killed in it",
                "sql": "SELECT format('{:,}', sum(deaths)::BIGINT) AS deaths "
                f"FROM {_CONFLICTS}.fct_country_year WHERE year = {_LAST_FULL_YEAR}",
                "chart": {"type": "kpi", "y": ["deaths"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "This year so far",
                "sql": "SELECT format('{:,}', sum(deaths)::BIGINT) AS preliminary "
                f"FROM {_CONFLICTS}.fct_country_year WHERE year > {_LAST_FULL_YEAR}",
                "chart": {"type": "kpi", "y": ["preliminary"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Events known until",
                "sql": f"SELECT max(date_end) AS until FROM {_CONFLICTS}.fct_event",
                "chart": {"type": "kpi", "y": ["until"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "People killed in each year by kind",
                "sql": f"SELECT year, kind, sum(deaths)::BIGINT AS deaths FROM {_CONFLICTS}.fct_country_year "
                "GROUP BY 1, 2 ORDER BY 1, 2",
                "chart": {"type": "line", "x": "year", "y": ["deaths"], "series": "kind"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "People killed in the last full year by country",
                "sql": "SELECT country_code, sum(deaths)::BIGINT AS deaths "
                f"FROM {_CONFLICTS}.fct_country_year WHERE year = {_LAST_FULL_YEAR} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "map", "places": "countries", "x": "country_code", "y": ["deaths"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Countries with most deaths in the last full year",
                "sql": "SELECT country, sum(deaths)::BIGINT AS deaths "
                f"FROM {_CONFLICTS}.fct_country_year WHERE year = {_LAST_FULL_YEAR} "
                "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "country", "y": ["deaths"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Parties with most deaths since the start of the last full year",
                "sql": "SELECT y.parties, p.country, sum(y.deaths)::BIGINT AS deaths, "
                "sum(y.deaths_civilians)::BIGINT AS civilians "
                f"FROM {_CONFLICTS}.fct_parties_year y JOIN {_CONFLICTS}.dim_parties p USING (parties_id) "
                f"WHERE y.year >= {_LAST_FULL_YEAR} GROUP BY ALL ORDER BY 3 DESC, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "The chosen country: people killed in each year",
                "sql": "SELECT year, sum(deaths_low)::BIGINT AS low, sum(deaths)::BIGINT AS best, "
                f"sum(deaths_high)::BIGINT AS high FROM {_CONFLICTS}.fct_country_year WHERE country = $country "
                "GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["low", "best", "high"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "The chosen country: deadliest places since the last full year",
                "sql": "SELECT coalesce(district, province) AS place, avg(latitude) AS latitude, "
                "avg(longitude) AS longitude, "
                f"sum(deaths)::BIGINT AS deaths FROM {_CONFLICTS}.fct_event WHERE country = $country "
                f"AND year >= {_LAST_FULL_YEAR} AND coalesce(district, province) IS NOT NULL AND latitude IS NOT NULL "
                "GROUP BY 1 ORDER BY 4 DESC, 1 LIMIT 100",
                "chart": {"type": "map", "places": "points", "x": "place", "y": ["deaths"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "The chosen country: newest events",
                "sql": "SELECT date_start, date_end, place, parties, deaths, deaths_civilians, is_preliminary "
                f"FROM {_CONFLICTS}.fct_event WHERE country = $country ORDER BY date_start DESC, event_id LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 23, "w": 12, "h": 7},
            },
        ],
    },
    "refugees": {
        "title": "Refugees and asylum",
        "pipeline": "refugees_medallion",
        "description": "People who fled abroad or are displaced in their own country since 1951, and requests for "
        "asylum (needs refugees_medallion). Without Palestine refugees whom UNRWA counts. Source: UNHCR Refugee "
        "Population Statistics Database, CC BY 4.0, unhcr.org/terms-use-datasets, changed. Not endorsed by UNHCR.",
        "parameters": [
            {"name": "country", "label": "Country", "type": "string", "default": "Ukraine"},
        ],
        "widgets": [
            {
                "title": "People who had fled abroad",
                "sql": "SELECT format('{:,}', sum(people_fled)::BIGINT) AS people "
                f"FROM {_REFUGEES}.fct_origin_asylum WHERE year = {_REFUGEES_YEAR}",
                "chart": {"type": "kpi", "y": ["people"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Displaced in their own country",
                "sql": "SELECT format('{:,}', sum(displaced_inside)::BIGINT) AS people "
                f"FROM {_REFUGEES}.fct_country_year WHERE year = {_REFUGEES_YEAR}",
                "chart": {"type": "kpi", "y": ["people"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Counted on",
                "sql": f"SELECT max(as_of_date) AS day FROM {_REFUGEES}.fct_country_year",
                "chart": {"type": "kpi", "y": ["day"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "New requests for asylum in the last full year",
                "sql": "SELECT format('{:,}', sum(new_applications)::BIGINT) AS requests "
                f"FROM {_REFUGEES}.fct_origin_asylum WHERE year = {_REFUGEES_FULL}",
                "chart": {"type": "kpi", "y": ["requests"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "People who fled, at the end of each year",
                "sql": "SELECT year, sum(refugees)::BIGINT AS refugees, sum(asylum_seekers)::BIGINT AS asylum_seekers, "
                f"sum(others_in_need)::BIGINT AS others_in_need FROM {_REFUGEES}.fct_origin_asylum "
                "WHERE is_complete GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["refugees", "asylum_seekers", "others_in_need"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Where people fled from",
                "sql": f"SELECT country_code, fled_from FROM {_REFUGEES}.fct_country_year "
                f"WHERE year = {_REFUGEES_YEAR} AND fled_from > 0 ORDER BY 1",
                "chart": {"type": "map", "places": "countries", "x": "country_code", "y": ["fled_from"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Countries that most people fled from",
                "sql": f"SELECT country, fled_from FROM {_REFUGEES}.fct_country_year WHERE year = {_REFUGEES_YEAR} "
                "ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "country", "y": ["fled_from"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Countries that host most of them",
                "sql": f"SELECT country, hosted FROM {_REFUGEES}.fct_country_year WHERE year = {_REFUGEES_YEAR} "
                "ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "country", "y": ["hosted"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "The chosen country: fled from it, displaced inside it, hosted by it",
                "sql": "SELECT year, fled_from AS fled, displaced_inside AS inside, hosted "
                f"FROM {_REFUGEES}.fct_country_year WHERE country = $country AND is_complete ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["fled", "inside", "hosted"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Where people from the chosen country are",
                "sql": "SELECT host, people_fled, refugees, asylum_seekers, others_in_need "
                f"FROM {_REFUGEES}.fct_origin_asylum WHERE origin = $country AND year = {_REFUGEES_YEAR} "
                "AND people_fled > 0 ORDER BY 2 DESC, 1 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Requests for asylum in the last full year, and how many were granted",
                "sql": "SELECT country, new_applications_here AS new_requests, decisions_here AS decisions, "
                "protection_rate_pct, most_came_from "
                f"FROM {_REFUGEES}.fct_country_year WHERE year = {_REFUGEES_FULL} AND new_applications_here > 0 "
                "ORDER BY 2 DESC, 1 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 23, "w": 12, "h": 7},
            },
        ],
    },
    "medicine-prices": {
        "title": "Prices of medicines in US pharmacies",
        "pipeline": "medicines_medallion",
        "description": "What US pharmacies pay for each medicine, since November 2013 (needs medicines_medallion). "
        "Averages before discounts, and not the prices for patients. From April 2024 to March 2025 the lists "
        "jumped from month to month. Source: National Average Drug Acquisition Cost, US Centers for Medicare & "
        "Medicaid Services.",
        "parameters": [
            {"name": "name", "label": "Medicine", "type": "string", "default": "Ozempic"},
        ],
        "widgets": [
            {
                "title": "Medicines in the newest price list",
                "sql": "SELECT format('{:,}', count(*)) AS medicines "
                f"FROM {_MEDICINES}.dim_medicine WHERE is_current",
                "chart": {"type": "kpi", "y": ["medicines"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Day of the newest list",
                "sql": f"SELECT max(as_of_date) AS day FROM {_MEDICINES}.dim_medicine",
                "chart": {"type": "kpi", "y": ["day"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Brands: times the generic",
                "sql": "SELECT round(median(times_generic_price), 1) AS times "
                f"FROM {_MEDICINES}.dim_medicine WHERE is_current",
                "chart": {"type": "kpi", "y": ["times"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Cheaper than a year ago",
                "sql": "SELECT format('{:.0f} %', 100 * avg((change_1y_pct < 0)::INTEGER)) AS share "
                f"FROM {_MEDICINES}.dim_medicine WHERE is_current AND change_1y_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["share"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Brands that cost most times their generic",
                "sql": f"SELECT medicine, times_generic_price, generic FROM {_MEDICINES}.dim_medicine "
                "WHERE is_current AND times_generic_price IS NOT NULL ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "medicine", "y": ["times_generic_price"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 8},
            },
            {
                "title": "Medicines by how their price changed within a year",
                "sql": "SELECT month, count(*) FILTER (change_1y_pct > 5) AS over_5_pct_dearer, "
                "count(*) FILTER (change_1y_pct < -5) AS over_5_pct_cheaper "
                f"FROM {_MEDICINES}.fct_medicine_month WHERE change_1y_pct IS NOT NULL GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["over_5_pct_dearer", "over_5_pct_cheaper"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 8},
            },
            {
                "title": "Became dearer in a year, medicines on prescription",
                "sql": "SELECT medicine, change_1y_pct, price_usd, unit, kind, change_5y_pct "
                f"FROM {_MEDICINES}.dim_medicine WHERE is_current AND NOT over_the_counter AND change_1y_pct > 0 "
                "ORDER BY change_1y_pct DESC, medicine LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 10, "w": 6, "h": 7},
            },
            {
                "title": "Became cheaper in a year, medicines on prescription",
                "sql": "SELECT medicine, change_1y_pct, price_usd, unit, kind, change_5y_pct "
                f"FROM {_MEDICINES}.dim_medicine WHERE is_current AND NOT over_the_counter AND change_1y_pct < 0 "
                "ORDER BY change_1y_pct, medicine LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 10, "w": 6, "h": 7},
            },
            {
                "title": "The chosen medicine: price of one unit, all strengths and forms",
                "sql": "SELECT medicine, price_usd, change_1y_pct, unit, change_5y_pct, generic, generic_price_usd, "
                f"first_month, as_of_date FROM {_MEDICINES}.dim_medicine WHERE lower(name) = lower($name) "
                "ORDER BY is_current DESC, medicine LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 17, "w": 6, "h": 7},
            },
            {
                "title": "The chosen medicine: price of one unit in each month, US dollars",
                "sql": "SELECT month, medicine, price_usd "
                f"FROM {_MEDICINES}.fct_medicine_month WHERE lower(name) = lower($name) ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month", "y": ["price_usd"], "series": "medicine"},
                "position": {"x": 6, "y": 17, "w": 6, "h": 7},
            },
        ],
    },
    "how-americans-live": {
        "title": "How Americans live",
        "pipeline": "households_medallion",
        "description": "Rent, incomes, poverty, jobs, homes and the way to work, by state, city and county (needs "
        "households_medallion). Estimates of a survey. The map of counties is about five years together. Source: "
        "American Community Survey, US Census Bureau.",
        "parameters": [
            {"name": "state", "label": "State (two letters, empty for all)", "type": "string", "default": ""},
        ],
        "widgets": [
            {
                "title": "Median rent in a month",
                "sql": f"SELECT format('${{:,}} in {{}}', rent_usd, year) AS rent FROM {_LIVING}.fct_usa_year "
                f"WHERE {_LIVING_NOW}",
                "chart": {"type": "kpi", "y": ["rent"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Median household income",
                "sql": f"SELECT format('${{:,}}', household_income_usd) AS income FROM {_LIVING}.fct_usa_year "
                f"WHERE {_LIVING_NOW}",
                "chart": {"type": "kpi", "y": ["income"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Below the poverty line (%)",
                "sql": f"SELECT poor_pct FROM {_LIVING}.fct_usa_year WHERE {_LIVING_NOW}",
                "chart": {"type": "kpi", "y": ["poor_pct"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Rent over 30% of income (%)",
                "sql": f"SELECT rent_over_30_pct FROM {_LIVING}.fct_usa_year WHERE {_LIVING_NOW}",
                "chart": {"type": "kpi", "y": ["rent_over_30_pct"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Median rent in a month, by state, US dollars",
                "sql": f"SELECT state_code, rent_usd FROM {_LIVING}.fct_state_year WHERE {_LIVING_NOW} ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["rent_usd"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Below the poverty line, by county (%)",
                "sql": f"SELECT county_code, poor_pct FROM {_LIVING}.fct_county_year "
                f"WHERE year = (SELECT max(year) FROM {_LIVING}.fct_county_year) ORDER BY 1",
                "chart": {"type": "map", "places": "us_counties", "x": "county_code", "y": ["poor_pct"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Large cities where rent takes most of the income (%)",
                "sql": f"SELECT city, rent_of_income_pct FROM {_LIVING}.fct_city_year WHERE {_LIVING_NOW} "
                "AND population >= 250000 AND $state IN ('', state_code) ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "city", "y": ["rent_of_income_pct"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "How people get to work, large cities (%)",
                "sql": "SELECT city, drive_alone_pct AS drive_alone, public_transport_pct AS public_transport, "
                "walk_pct AS walk, work_from_home_pct AS work_from_home "
                f"FROM {_LIVING}.fct_city_year WHERE {_LIVING_NOW} AND $state IN ('', state_code) "
                "ORDER BY population DESC LIMIT 15",
                "chart": {
                    "type": "bar",
                    "x": "city",
                    "y": ["drive_alone", "public_transport", "walk", "work_from_home"],
                    "stacked": True,
                },
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Cities where rent rose most in a year, larger than the margins of error (%)",
                "sql": "SELECT city, rent_change_pct, rent_usd, rent_margin_usd, household_income_usd, population "
                f"FROM {_LIVING}.fct_city_year WHERE {_LIVING_NOW} AND rent_change_is_clear AND rent_change_pct > 0 "
                "AND $state IN ('', state_code) ORDER BY rent_change_pct DESC, city LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "States: work, schooling and money",
                "sql": "SELECT state, household_income_usd, poor_pct, unemployed_pct, rent_usd, home_value_usd, "
                "degree_pct, no_health_insurance_pct, born_abroad_pct, commute_minutes "
                f"FROM {_LIVING}.fct_state_year WHERE {_LIVING_NOW} AND $state IN ('', state_code) "
                "ORDER BY household_income_usd DESC",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "security-flaws": {
        "title": "Security flaws and attacks",
        "pipeline": "vulnerabilities_medallion",
        "description": "Publicly known security flaws of software and devices, which of them are used in attacks, and "
        "whose products they are in (needs vulnerabilities_medallion). Sources: NVD, CISA, EPSS, CVE and CWE (MITRE). "
        "Not endorsed by any of them.",
        "parameters": [],
        "widgets": [
            {
                "title": "New flaws in the last whole month",
                "sql": f"SELECT flaws FROM {_FLAWS}.fct_month WHERE is_complete ORDER BY month DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["flaws"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Flaws used in attacks, added in 30 days",
                "sql": f"SELECT count(*) AS flaws FROM {_FLAWS}.fct_exploited "
                f"WHERE added_on > (SELECT max(added_on) FROM {_FLAWS}.fct_exploited) - INTERVAL 30 DAY",
                "chart": {"type": "kpi", "y": ["flaws"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Of all flaws used in attacks, by ransomware",
                "sql": "SELECT format('{:.0f} %', 100 * avg(is_ransomware::INTEGER)) AS share "
                f"FROM {_FLAWS}.fct_exploited",
                "chart": {"type": "kpi", "y": ["share"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "New flaws by month",
                "sql": f"SELECT month, flaws, critical FROM {_FLAWS}.fct_month "
                "WHERE is_complete AND month >= DATE '2015-01-01' ORDER BY month",
                "chart": {"type": "line", "x": "month", "y": ["flaws", "critical"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Whose products are attacked: flaws added in a year",
                "sql": f"SELECT maker_name, count(*) AS flaws FROM {_FLAWS}.fct_exploited "
                f"WHERE added_on > (SELECT max(added_on) FROM {_FLAWS}.fct_exploited) - INTERVAL 1 YEAR "
                "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "bar", "x": "maker_name", "y": ["flaws"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Newest flaws that are used in attacks",
                "sql": "SELECT added_on, maker_name, product, attack_name, severity, days_until_known, is_ransomware, "
                f"due_on, cve_id FROM {_FLAWS}.fct_exploited ORDER BY added_on DESC, cve_id DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 8, "w": 12, "h": 7},
            },
            {
                "title": "Kinds of mistakes behind attacks",
                "sql": f"SELECT name, exploited, flaws FROM {_FLAWS}.dim_weakness ORDER BY 2 DESC, 1 LIMIT 15",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Not on the list yet, but the most likely to be attacked (published in 90 days)",
                "sql": "SELECT cve_id, round(100 * attack_probability, 1) AS likely_pct, maker_name, product, severity "
                f"FROM {_FLAWS}.dim_flaw WHERE NOT is_exploited AND attack_probability IS NOT NULL "
                f"AND published_on > (SELECT max(published_on) FROM {_FLAWS}.dim_flaw) - INTERVAL 90 DAY "
                "ORDER BY attack_probability DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 7},
            },
        ],
    },
    "market-stress": {
        "title": "Stress in financial markets",
        "pipeline": "market_stress_medallion",
        "description": "How stressed the markets of the world are since 2000, why, and the worst days: the Financial "
        "Stress Index of the US Office of Financial Research (needs market_stress_medallion). 0 is a normal day.",
        "parameters": [],
        "widgets": [
            {
                "title": "Stress now (0 is normal)",
                "sql": f"SELECT round(stress, 2) AS stress FROM {_STRESS}_day ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["stress"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Calmer than this many days",
                "sql": f"SELECT format('{{:.0f}}%', calmer_than_pct) AS since_2000 FROM {_STRESS}_day "
                "ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["since_2000"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Change in a month",
                "sql": f"SELECT round(change_1m, 2) AS change FROM {_STRESS}_day ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Newest day",
                "sql": f"SELECT strftime(max(day), '%-d %b %Y') AS day FROM {_STRESS}_day",
                "chart": {"type": "kpi", "y": ["day"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Stress since 2000 (mean of the month, 0 is normal)",
                "sql": "SELECT date_trunc('month', day)::DATE AS month, round(avg(stress), 2) AS stress "
                f"FROM {_STRESS}_day GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["stress"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 7},
            },
            {
                "title": "Where it came from in the last two years (mean of the month)",
                "sql": "SELECT date_trunc('month', day)::DATE AS month, cause, round(avg(part), 2) AS stress FROM "
                '(SELECT day, credit AS "Credit", shares AS "Share prices", safe_assets AS "Flight to safety", '
                f'funding AS "Money for banks", volatility AS "Swinging prices" FROM {_STRESS}_day '
                f"WHERE day > (SELECT max(day) FROM {_STRESS}_day) - INTERVAL 2 YEAR) "
                'UNPIVOT (part FOR cause IN ("Credit", "Share prices", "Flight to safety", '
                '"Money for banks", "Swinging prices")) GROUP BY 1, 2 ORDER BY 1, 2',
                "chart": {"type": "line", "x": "month", "y": ["stress"], "series": "cause"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "The worst day of each year",
                "sql": "SELECT highest_stress AS stress, worst_day, worst_day_cause AS main_cause, mean_stress "
                f"FROM {_STRESS}_year ORDER BY highest_stress DESC",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
        ],
    },
    "exoplanets": {
        "title": "Planets around other stars",
        "pipeline": "exoplanets_medallion",
        "description": "Every confirmed planet around another star: how many there are, when and how they were found, "
        "how large they are, and the nearest that get about as much light as Earth, from the NASA Exoplanet Archive "
        "(needs exoplanets_medallion).",
        "parameters": [],
        "widgets": [
            {
                "title": "Confirmed planets",
                "sql": f"SELECT count(*) AS planets FROM {_PLANETS}",
                "chart": {"type": "kpi", "y": ["planets"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Stars with planets",
                "sql": f"SELECT count(DISTINCT star) AS stars FROM {_PLANETS}",
                "chart": {"type": "kpi", "y": ["stars"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Found in the newest year",
                "sql": f"SELECT planets FROM {_PLANETS}s_year ORDER BY discovery_year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["planets"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Small and temperate",
                "sql": f"SELECT count(*) AS planets FROM {_PLANETS} WHERE is_temperate AND radius_earths < 1.6",
                "chart": {"type": "kpi", "y": ["planets"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "All planets found so far",
                "sql": f"SELECT discovery_year AS year, planets_so_far AS planets FROM {_PLANETS}s_year ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["planets"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Planets found in each year, by method",
                "sql": "SELECT discovery_year AS year, by_transit AS transit, by_radial_velocity AS radial_velocity, "
                f"by_other_methods AS other FROM {_PLANETS}s_year ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["transit", "radial_velocity", "other"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Planets by size",
                "sql": f"SELECT size_class, count(*) AS planets FROM {_PLANETS} WHERE size_class IS NOT NULL "
                "GROUP BY 1 ORDER BY min(radius_earths)",
                "chart": {"type": "bar", "x": "size_class", "y": ["planets"]},
                "position": {"x": 0, "y": 9, "w": 4, "h": 7},
            },
            {
                "title": "Who found them",
                "sql": f"SELECT found_by, planets, share_pct, first_year, main_method FROM {_PLANETS}_finder "
                "ORDER BY finder_rank LIMIT 12",
                "chart": {"type": "table"},
                "position": {"x": 4, "y": 9, "w": 4, "h": 7},
            },
            {
                "title": "The nearest small planets that get about as much light as Earth",
                "sql": "SELECT planet, distance_light_years AS light_years, radius_earths, light_vs_earth, "
                f"discovery_year AS found FROM {_PLANETS} WHERE is_temperate AND radius_earths < 1.6 "
                "ORDER BY distance_light_years LIMIT 12",
                "chart": {"type": "table"},
                "position": {"x": 8, "y": 9, "w": 4, "h": 7},
            },
        ],
    },
    "mortgages": {
        "title": "US mortgages",
        "pipeline": "mortgages_medallion",
        "description": "How many people in the United States borrow to buy a home or refinance, how often lenders say "
        "no, the largest lenders, and one state (needs mortgages_medallion). The figures do not know incomes, debts "
        "and credit scores, so they do not say why groups differ.",
        "parameters": [{"name": "state", "type": "string", "label": "State", "default": "Texas"}],
        "widgets": [
            {
                "title": "Mortgages to buy a home",
                "sql": "SELECT format('{:.2f} million', purchase_loans / 1e6) AS loans "
                f"FROM {_MORTGAGES}.fct_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["loans"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Against the year before (%)",
                "sql": "SELECT round(purchase_change_1y_pct, 1) AS percent "
                f"FROM {_MORTGAGES}.fct_year ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Mean mortgage for a home",
                "sql": f"SELECT format('${{:,.0f}}', mean_purchase_loan_usd) AS dollars FROM {_MORTGAGES}.fct_year "
                "ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["dollars"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Lenders say no, newest year",
                "sql": f"SELECT format('{{:.1f}}%', denied_pct) AS denied FROM {_MORTGAGES}.fct_year "
                "ORDER BY year DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["denied"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Mortgages by purpose (million a year)",
                "sql": f"SELECT year::VARCHAR AS year, group_name, loans / 1e6 AS million "
                f"FROM {_MORTGAGES}.fct_group_year WHERE divided_by = 'Purpose' AND group_name NOT IN "
                "('Other purpose', 'Purpose not given') ORDER BY 1, 2",
                "chart": {"type": "line", "x": "year", "y": ["million"], "series": "group_name"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "How often lenders say no by purpose (% of decided applications)",
                "sql": f"SELECT year::VARCHAR AS year, group_name, denied_pct AS percent "
                f"FROM {_MORTGAGES}.fct_group_year WHERE divided_by = 'Purpose' AND group_name NOT IN "
                "('Other purpose', 'Purpose not given') ORDER BY 1, 2",
                "chart": {"type": "line", "x": "year", "y": ["percent"], "series": "group_name"},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "People who want to buy a home and get a no, by state (%, newest year)",
                "sql": f"SELECT state_code, purchase_denied_pct FROM {_MORTGAGES}.fct_state_year "
                f"WHERE year = (SELECT max(year) FROM {_MORTGAGES}.fct_year) ORDER BY 1",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["purchase_denied_pct"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "The largest lenders (share of all mortgages in %, newest year)",
                "sql": "SELECT share_pct, lender, loans, denied_pct, mean_loan_usd "
                f"FROM {_MORTGAGES}.fct_lender_year WHERE year = (SELECT max(year) FROM {_MORTGAGES}.fct_year) "
                "ORDER BY lender_rank LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Mortgages in the state above (a year)",
                "sql": f"SELECT year::VARCHAR AS year, purchase_loans, refinance_loans "
                f"FROM {_MORTGAGES}.fct_state_year WHERE state_name = $state ORDER BY year",
                "chart": {"type": "bar", "x": "year", "y": ["purchase_loans", "refinance_loans"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "Refused in that state by race (%, incomes not known)",
                "sql": f"SELECT group_name, denied_pct AS percent FROM {_MORTGAGES}.fct_state_group_year "
                f"WHERE state_name = $state AND divided_by = 'Race' "
                f"AND year = (SELECT max(year) FROM {_MORTGAGES}.fct_year) AND decided >= 100 AND "
                "group_name <> 'Written in own words' ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "group_name", "y": ["percent"]},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "occupations": {
        "title": "Occupations and AI",
        "pipeline": "occupations_medallion",
        "description": "In which occupations people use AI, what robots can do, and the skills, tasks and software of "
        "one occupation, from O*NET and the Anthropic Economic Index (needs occupations_medallion). It shows use, and "
        "does not predict jobs.",
        "parameters": [
            {"name": "occupation", "type": "string", "label": "Occupation", "default": "Software Developers"},
        ],
        "widgets": [
            {
                "title": "Occupations",
                "sql": f"SELECT count(*) AS occupations FROM {_WORK}.dim_occupation",
                "chart": {"type": "kpi", "y": ["occupations"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "With no use of AI seen (%)",
                "sql": "SELECT round(100 * avg((ai_exposure_pct = 0)::INTEGER)) AS percent "
                f"FROM {_WORK}.fct_occupation WHERE ai_exposure_pct IS NOT NULL",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "AI use in the occupation",
                "sql": "SELECT format('{:.0f} of 100', ai_exposure_pct) AS ai_exposure "
                f"FROM {_WORK}.fct_occupation WHERE occupation = $occupation",
                "chart": {"type": "kpi", "y": ["ai_exposure"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Its usual education",
                "sql": f"SELECT typical_education FROM {_WORK}.fct_occupation WHERE occupation = $occupation",
                "chart": {"type": "kpi", "y": ["typical_education"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "AI use by group of occupations (0 to 100, mean)",
                "sql": f"SELECT occupation_group, ai_exposure_pct FROM {_WORK}.fct_occupation_group "
                "WHERE ai_exposure_pct IS NOT NULL ORDER BY ai_exposure_pct DESC",
                "chart": {"type": "bar", "x": "occupation_group", "y": ["ai_exposure_pct"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "What robots can do by group (0 nothing to 3 anywhere, mean)",
                "sql": f"SELECT occupation_group, robot_exposure FROM {_WORK}.fct_occupation_group "
                "WHERE robot_exposure IS NOT NULL ORDER BY robot_exposure DESC",
                "chart": {"type": "bar", "x": "occupation_group", "y": ["robot_exposure"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Occupations in which people use AI the most",
                "sql": "SELECT ai_exposure_pct AS ai_use, occupation, typical_education, top_skills "
                f"FROM {_WORK}.fct_occupation WHERE ai_exposure_pct IS NOT NULL ORDER BY ai_exposure_rank LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Tasks of the occupation above, and the use of AI for each (0 to 100)",
                "sql": f"SELECT ai_coverage_pct AS ai_use, task, importance FROM {_WORK}.fct_occupation_task "
                "WHERE occupation = $occupation ORDER BY ai_coverage_pct DESC NULLS LAST, importance DESC LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Its most important skills (1 to 5)",
                "sql": f"SELECT skill, importance FROM {_WORK}.fct_occupation_skill WHERE occupation = $occupation "
                "AND kind = 'Skill' ORDER BY importance DESC, skill LIMIT 15",
                "chart": {"type": "bar", "x": "skill", "y": ["importance"]},
                "position": {"x": 0, "y": 16, "w": 6, "h": 6},
            },
            {
                "title": "Occupations like it",
                "sql": "SELECT related_ai_exposure_pct AS ai_use, related_occupation, closeness "
                f"FROM {_WORK}.fct_related_occupation WHERE occupation = $occupation ORDER BY position LIMIT 20",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 6},
            },
        ],
    },
    "government-cash": {
        "title": "Daily money of the US government",
        "pipeline": "government_cash_medallion",
        "description": "What the US government takes in and pays out until yesterday: tariffs and what is paid back, "
        "Social Security, interest, defense and one line of your choice, from the Daily Treasury Statement (needs "
        "government_cash_medallion).",
        "parameters": [
            {"name": "theme", "type": "string", "label": "Theme", "default": "Social Security"},
            {"name": "line", "type": "string", "label": "Line of the statement", "default": "NASA"},
        ],
        "widgets": [
            {
                "title": "Newest day",
                "sql": f"SELECT CAST(max(day) AS VARCHAR) AS newest_day FROM {_CASH}.fct_day",
                "chart": {"type": "kpi", "y": ["newest_day"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Deficit, 12 months (billion $)",
                "sql": "SELECT round(-balance_12m_usd / 1e9) AS deficit "
                f"FROM {_CASH}.fct_day ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["deficit"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Tariffs, 12 months (billion $)",
                "sql": f"SELECT round(customs_12m_usd / 1e9) AS tariffs FROM {_CASH}.fct_day ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["tariffs"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Interest, 12 months (billion $)",
                "sql": "SELECT round(interest_12m_usd / 1e9) AS interest "
                f"FROM {_CASH}.fct_day ORDER BY day DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["interest"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Income and spending of twelve months (billion $)",
                "sql": "SELECT day, round(income_12m_usd / 1e9) AS income, round(spending_12m_usd / 1e9) AS spending "
                f"FROM {_CASH}.fct_day WHERE income_12m_usd IS NOT NULL "
                f"AND day IN (SELECT max(day) FROM {_CASH}.fct_day GROUP BY date_trunc('month', day)) ORDER BY day",
                "chart": {"type": "line", "x": "day", "y": ["income", "spending"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Tariffs taken in, and paid out by the customs agency (billion $ a month)",
                "sql": "SELECT month, round(sum(usd) FILTER (theme = 'Customs duties') / 1e9, 1) AS taken_in, "
                "round(sum(usd) FILTER (theme = 'Customs refunds and border agency') / 1e9, 1) AS paid_out "
                f"FROM {_CASH}.fct_theme_month WHERE month >= DATE '2022-01-01' AND is_complete "
                "GROUP BY month ORDER BY month",
                "chart": {"type": "line", "x": "month", "y": ["taken_in", "paid_out"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Where the money went, last full financial year (billion $)",
                "sql": f"SELECT theme, round(usd / 1e9) AS spending FROM {_CASH}.fct_theme_year "
                "WHERE direction = 'Withdrawals' AND NOT is_financing AND fiscal_year = "
                f"(SELECT max(fiscal_year) FROM {_CASH}.fct_theme_year WHERE is_complete) ORDER BY usd DESC",
                "chart": {"type": "bar", "x": "theme", "y": ["spending"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "This financial year against the same days a year ago",
                "sql": "SELECT change_1y_pct, CASE direction WHEN 'Deposits' THEN 'in' ELSE 'out' END AS way, theme, "
                "round(usd / 1e9, 1) AS billion_usd, round(year_before_usd / 1e9, 1) AS a_year_ago "
                f"FROM {_CASH}.fct_theme_year WHERE NOT is_financing "
                f"AND fiscal_year = (SELECT max(fiscal_year) FROM {_CASH}.fct_theme_year) "
                "ORDER BY abs(usd - year_before_usd) DESC NULLS LAST LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "The theme above by month (billion $, twelve months)",
                "sql": "SELECT month, CASE direction WHEN 'Deposits' THEN 'in' ELSE 'out' END AS way, "
                f"round(last_12m_usd / 1e9, 1) AS billion_usd FROM {_CASH}.fct_theme_month "
                "WHERE theme = $theme AND last_12m_usd IS NOT NULL ORDER BY month, way",
                "chart": {"type": "line", "x": "month", "y": ["billion_usd"], "series": "way"},
                "position": {"x": 0, "y": 15, "w": 6, "h": 6},
            },
            {
                "title": "The line above by month (million $)",
                "sql": "SELECT date_trunc('month', day)::DATE AS month, round(sum(usd) / 1e6) AS million_usd "
                f"FROM {_CASH}.fct_item_day WHERE item = $line GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["million_usd"]},
                "position": {"x": 6, "y": 15, "w": 6, "h": 6},
            },
        ],
    },
    "foods": {
        "title": "What is in food",
        "pipeline": "foods_medallion",
        "description": "Which foods have the most of a nutrient, what one food has of all of them, protein and sugar, "
        "from FoodData Central of the US Department of Agriculture (needs foods_medallion).",
        "parameters": [
            {"name": "nutrient", "type": "string", "label": "Nutrient", "default": "Iron"},
            {"name": "food", "type": "string", "label": "Food", "default": "Broccoli, raw"},
        ],
        "widgets": [
            {
                "title": "Foods",
                "sql": f"SELECT count(*) AS foods FROM {_FOODS}.fct_food",
                "chart": {"type": "kpi", "y": ["foods"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Need of an adult in a day",
                "sql": "SELECT format('{:g} {}', daily_value, unit) AS daily_value "
                f"FROM {_FOODS}.dim_nutrient WHERE nutrient = $nutrient",
                "chart": {"type": "kpi", "y": ["daily_value"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Calories in 100 g of the food",
                "sql": f"SELECT energy_kcal FROM {_FOODS}.fct_food WHERE food = $food ORDER BY food_source LIMIT 1",
                "chart": {"type": "kpi", "y": ["energy_kcal"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "A usual portion of it",
                "sql": "SELECT portion || ' (' || round(portion_g)::INTEGER || ' g)' AS portion "
                f"FROM {_FOODS}.fct_food WHERE food = $food ORDER BY portion IS NULL, food_source LIMIT 1",
                "chart": {"type": "kpi", "y": ["portion"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Most of the nutrient above in a usual portion (% of the need of a day)",
                "sql": "SELECT round(day_share_per_portion_pct) AS percent, food, portion, round(portion_g) AS grams, "
                f"amount_per_portion, unit FROM {_FOODS}.fct_food_nutrient WHERE nutrient = $nutrient "
                "AND food_source = 'As people eat them' ORDER BY day_share_per_portion_pct DESC NULLS LAST, "
                "amount_per_portion DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "What 100 g of the food above have (% of the need of a day)",
                "sql": f"SELECT nutrient, max(day_share_per_100g_pct) AS percent FROM {_FOODS}.fct_food_nutrient "
                "WHERE food = $food AND day_share_per_100g_pct > 0 GROUP BY nutrient ORDER BY percent DESC LIMIT 20",
                "chart": {"type": "bar", "x": "nutrient", "y": ["percent"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Protein in 100 g, by group of foods (g, middle food)",
                "sql": f"SELECT food_group, protein_g FROM {_FOODS}.fct_food_group WHERE foods >= 10 "
                "ORDER BY protein_g DESC LIMIT 20",
                "chart": {"type": "bar", "x": "food_group", "y": ["protein_g"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 6},
            },
            {
                "title": "Sugar in 100 g, by group of foods (g, middle food)",
                "sql": f"SELECT food_group, sugar_g FROM {_FOODS}.fct_food_group WHERE foods >= 10 "
                "ORDER BY sugar_g DESC LIMIT 20",
                "chart": {"type": "bar", "x": "food_group", "y": ["sugar_g"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 6},
            },
            {
                "title": "Most protein for the calories (g in 100 kcal)",
                "sql": "SELECT round(protein_per_100_kcal_g) AS protein_g, food, food_group, energy_kcal AS kcal_100g "
                f"FROM {_FOODS}.fct_food WHERE food_source = 'As people eat them' AND fct_food.protein_g >= 5 "
                "ORDER BY protein_per_100_kcal_g DESC NULLS LAST LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Too much of a good thing: high in salt, fat or cholesterol in one portion",
                "sql": f"SELECT portion_kcal AS kcal, food, high_in, portion FROM {_FOODS}.fct_food "
                "WHERE food_source = 'As people eat them' AND high_in IS NOT NULL "
                "ORDER BY len(string_split(high_in, ', ')) DESC, portion_kcal DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 7},
            },
        ],
    },
    "hurricanes": {
        "title": "Hurricanes",
        "pipeline": "hurricanes_medallion",
        "description": "The newest Atlantic season against the normal, hurricanes since 1851, where they came ashore, "
        "and the track of a storm on the map, from the National Hurricane Center (needs hurricanes_medallion).",
        "parameters": [
            {"name": "storm", "type": "string", "label": "Storm with its season", "default": "Katrina (2005)"},
        ],
        "widgets": [
            {
                "title": "Newest Atlantic season",
                "sql": f"SELECT season::VARCHAR AS season FROM {_HURRICANES}.fct_season "
                "WHERE basin_code = 'AL' ORDER BY season DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["season"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Named storms",
                "sql": f"SELECT named_storms FROM {_HURRICANES}.fct_season "
                "WHERE basin_code = 'AL' ORDER BY season DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["named_storms"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Hurricanes",
                "sql": f"SELECT hurricanes FROM {_HURRICANES}.fct_season "
                "WHERE basin_code = 'AL' ORDER BY season DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["hurricanes"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Energy, % of a normal season",
                "sql": f"SELECT round(energy_of_normal_pct) AS percent FROM {_HURRICANES}.fct_season "
                "WHERE basin_code = 'AL' ORDER BY season DESC LIMIT 1",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Atlantic hurricanes in each season",
                "sql": "SELECT season, hurricanes - major_hurricanes AS category_1_and_2, major_hurricanes AS "
                f"category_3_to_5 FROM {_HURRICANES}.fct_season WHERE basin_code = 'AL' AND season >= 1950 ORDER BY 1",
                "chart": {"type": "bar", "x": "season", "y": ["category_3_to_5", "category_1_and_2"], "stacked": True},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Track of the storm above (wind, miles an hour)",
                "sql": "SELECT strftime(observed_at, '%d %B, %H:%M') || ' ' || coalesce(kind, '') AS place, latitude, "
                f"longitude, wind_mph FROM {_HURRICANES}.fct_track WHERE storm = $storm ORDER BY observed_at",
                "chart": {"type": "map", "places": "points", "x": "place", "y": ["wind_mph"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Hurricanes that came ashore in each state of the USA since 1851",
                "sql": "SELECT state, major_hurricanes AS category_3_to_5, hurricanes - major_hurricanes AS "
                f"category_1_and_2 FROM {_HURRICANES}.fct_us_state WHERE hurricanes > 0 ORDER BY hurricanes DESC",
                "chart": {"type": "bar", "x": "state", "y": ["category_3_to_5", "category_1_and_2"], "stacked": True},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Where major hurricanes came ashore since 1950 (miles an hour)",
                "sql": "SELECT storm || ', ' || place AS landfall, latitude, longitude, wind_mph "
                f"FROM {_HURRICANES}.fct_landfall WHERE category >= 3 AND season >= 1950 ORDER BY wind_mph DESC",
                "chart": {"type": "map", "places": "points", "x": "landfall", "y": ["wind_mph"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "The strongest hurricanes",
                "sql": "SELECT storm, basin, category, max_wind_mph, min_pressure_hpa, landfall_places, usa_category "
                f"FROM {_HURRICANES}.fct_storm WHERE category = 5 "
                "ORDER BY max_wind_mph DESC, min_pressure_hpa NULLS LAST LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 6, "h": 7},
            },
            {
                "title": "The last hurricanes that hit the USA",
                "sql": "SELECT observed_at::DATE AS day, storm, place, category, wind_mph "
                f"FROM {_HURRICANES}.fct_landfall WHERE country_code = 'USA' AND category >= 1 "
                "ORDER BY observed_at DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 14, "w": 6, "h": 7},
            },
        ],
    },
    "borders": {
        "title": "Who enters the USA by land",
        "pipeline": "borders_medallion",
        "description": "People, cars and trucks from Mexico and Canada since 1996, and the busiest border crossings on "
        "the map, from the Bureau of Transportation Statistics (needs borders_medallion).",
        "parameters": [
            {"name": "port", "type": "string", "label": "Border crossing", "default": "Laredo, Texas"},
        ],
        "widgets": [
            {
                "title": "From Mexico in 12 months",
                "sql": "SELECT round(sum(people) / 1e6, 1) AS million_people "
                f"FROM {_BORDERS}.fct_port WHERE country = 'Mexico'",
                "chart": {"type": "kpi", "y": ["million_people"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "From Canada in 12 months",
                "sql": "SELECT round(sum(people) / 1e6, 1) AS million_people "
                f"FROM {_BORDERS}.fct_port WHERE country = 'Canada'",
                "chart": {"type": "kpi", "y": ["million_people"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Trucks in 12 months",
                "sql": f"SELECT round(sum(trucks) / 1e6, 1) AS million FROM {_BORDERS}.fct_port",
                "chart": {"type": "kpi", "y": ["million"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Counted until",
                "sql": f"SELECT strftime(max(until_month), '%B %Y') AS month FROM {_BORDERS}.fct_port",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "People who enter by land each month (million)",
                "sql": f"SELECT month, country, round(people / 1e6, 2) AS million FROM {_BORDERS}.fct_border_month "
                "ORDER BY month, country",
                "chart": {"type": "line", "x": "month", "y": ["million"], "series": "country"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Border crossings by people in the last 12 months (million)",
                "sql": "SELECT port, latitude, longitude, round(people / 1e6, 2) AS million "
                f"FROM {_BORDERS}.fct_port WHERE latitude IS NOT NULL AND people > 0 ORDER BY people DESC",
                "chart": {"type": "map", "places": "points", "x": "port", "y": ["million"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Trucks that enter each year (million, full years)",
                "sql": f"SELECT year, country, round(trucks / 1e6, 2) AS million FROM {_BORDERS}.fct_border_year "
                "WHERE is_complete ORDER BY year, country",
                "chart": {"type": "line", "x": "year", "y": ["million"], "series": "country"},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "The border crossing above: people and trucks each month (thousand)",
                "sql": "SELECT month, round(people / 1000, 1) AS people, round(trucks / 1000, 1) AS trucks "
                f"FROM {_BORDERS}.fct_port_month WHERE port = $port ORDER BY month",
                "chart": {"type": "line", "x": "month", "y": ["people", "trucks"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "The busiest border crossings in the last 12 months",
                "sql": "SELECT rank_people AS rank, port, country, people, pedestrians, cars, trucks, "
                "round(people_change_1y_pct, 1) AS people_change_pct, round(trucks_change_1y_pct, 1) AS "
                "trucks_change_pct, round(share_of_border_pct, 1) AS share_of_border_pct, busiest_year "
                f"FROM {_BORDERS}.fct_port ORDER BY rank_people LIMIT 40",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 12, "h": 7},
            },
        ],
    },
    "wealth": {
        "title": "Who owns the wealth of the USA",
        "pipeline": "wealth_medallion",
        "description": "How much the top 1%, the bottom half, generations, ages and others own and owe since 1989, "
        "from the Federal Reserve (needs wealth_medallion).",
        "parameters": [
            {
                "name": "grouping",
                "type": "string",
                "label": "Group by: wealth, income, age, generation, education or race",
                "default": "generation",
            }
        ],
        "widgets": [
            {
                "title": "Wealth of all US households",
                "sql": "SELECT format('{:.0f} trillion USD', net_worth_usd / 1e12) AS wealth "
                f"FROM {_WEALTH}.fct_group WHERE group_name = 'All households'",
                "chart": {"type": "kpi", "y": ["wealth"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "The top 1% own of it (%)",
                "sql": "SELECT round(share_of_net_worth_pct, 1) AS percent "
                f"FROM {_WEALTH}.fct_group WHERE group_name = 'Top 1%'",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "The bottom half owns of it (%)",
                "sql": "SELECT round(share_of_net_worth_pct, 1) AS percent "
                f"FROM {_WEALTH}.fct_group WHERE group_name = 'Bottom 50%'",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "In the top 1% from a wealth of",
                "sql": "SELECT format('{:.1f} million USD', minimum_to_be_in_it_usd / 1e6) AS wealth "
                f"FROM {_WEALTH}.fct_group WHERE group_name = 'Top 1%'",
                "chart": {"type": "kpi", "y": ["wealth"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Share of all wealth, by wealth of the households (%)",
                "sql": "SELECT quarter_end, q.group_name, round(share_of_net_worth_pct, 2) AS percent "
                f"FROM {_WEALTH}.fct_group_quarter q JOIN {_WEALTH}.dim_group g USING (group_code) "
                "WHERE g.grouping = 'wealth' AND NOT is_combined ORDER BY quarter_end, sort_order",
                "chart": {
                    "type": "area",
                    "x": "quarter_end",
                    "y": ["percent"],
                    "series": "group_name",
                    "stacked": True,
                },
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Share of all wealth, by the grouping above (%)",
                "sql": "SELECT quarter_end, q.group_name, round(share_of_net_worth_pct, 2) AS percent "
                f"FROM {_WEALTH}.fct_group_quarter q JOIN {_WEALTH}.dim_group g USING (group_code) "
                "WHERE g.grouping = $grouping AND NOT is_combined ORDER BY quarter_end, sort_order",
                "chart": {
                    "type": "area",
                    "x": "quarter_end",
                    "y": ["percent"],
                    "series": "group_name",
                    "stacked": True,
                },
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Wealth per household, by the grouping above (thousand USD, a mean)",
                "sql": "SELECT f.group_name, round(net_worth_per_household_usd / 1000) AS thousand_usd "
                f"FROM {_WEALTH}.fct_group f JOIN {_WEALTH}.dim_group g USING (group_code) "
                "WHERE g.grouping = $grouping AND NOT is_combined ORDER BY sort_order",
                "chart": {"type": "bar", "x": "group_name", "y": ["thousand_usd"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "What the top 10% and the bottom half have of everything (%)",
                "sql": "SELECT h.item, round(max(share_of_all_pct) FILTER (group_name = 'Top 10%'), 1) AS top_10, "
                "round(max(share_of_all_pct) FILTER (group_name = 'Bottom 50%'), 1) AS bottom_50 "
                f"FROM {_WEALTH}.fct_holding_quarter h JOIN {_WEALTH}.dim_item i USING (item_code) "
                f"WHERE quarter_end = (SELECT max(quarter_end) FROM {_WEALTH}.fct_holding_quarter) AND item_code IN "
                "('stocks', 'businesses', 'real_estate', 'dc_pensions', 'deposits', 'durables', 'mortgages', "
                "'consumer_credit') GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "item", "y": ["top_10", "bottom_50"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "All groups now",
                "sql": "SELECT f.grouping, f.group_name, round(net_worth_usd / 1e12, 1) AS wealth_trillion_usd, "
                "round(share_of_net_worth_pct, 1) AS share_pct, round(share_of_households_pct, 1) AS households_pct, "
                "round(net_worth_per_household_usd)::BIGINT AS usd_per_household, "
                "round(net_worth_change_1y_pct, 1) AS change_1y_pct, round(debts_of_assets_pct, 1) AS debts_pct, "
                "round(share_of_all_stocks_pct, 1) AS of_all_stocks_pct, largest_asset, "
                "minimum_to_be_in_it_usd::BIGINT AS from_usd "
                f"FROM {_WEALTH}.fct_group f JOIN {_WEALTH}.dim_group g USING (group_code) ORDER BY sort_order",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 12, "h": 7},
            },
        ],
    },
    "space": {
        "title": "Rockets, satellites and space debris",
        "pipeline": "space_medallion",
        "description": "Every rocket launch into orbit since 1957, where rockets start, who has the most satellites, "
        "and how much debris flies around the Earth (needs space_medallion).",
        "parameters": [{"name": "country", "type": "string", "label": "Country, such as Japan", "default": "China"}],
        "widgets": [
            {
                "title": "Launches into orbit this year",
                "sql": f"SELECT count(*) AS launches FROM {_SPACE}.fct_launch "
                f"WHERE year = (SELECT max(year) FROM {_SPACE}.fct_launch)",
                "chart": {"type": "kpi", "y": ["launches"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Success this year",
                "sql": "SELECT round(100.0 * count(*) FILTER (is_success) / count(*), 1) AS percent "
                f"FROM {_SPACE}.fct_launch WHERE year = (SELECT max(year) FROM {_SPACE}.fct_launch)",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Satellites that work",
                "sql": f"SELECT count(*) AS satellites FROM {_SPACE}.fct_object WHERE is_active",
                "chart": {"type": "kpi", "y": ["satellites"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Stages, parts and debris in orbit",
                "sql": f"SELECT sum(debris_in_orbit)::BIGINT AS pieces FROM {_SPACE}.fct_country",
                "chart": {"type": "kpi", "y": ["pieces"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Launches in a year, by country",
                "sql": "SELECT make_date(year, 1, 1) AS year, CASE WHEN country IN ('Soviet Union', 'Russia') "
                "THEN 'Soviet Union, Russia' WHEN country IN ('United States', 'China') THEN country "
                "ELSE 'All others' END AS country, "
                f"sum(launches)::BIGINT AS launches FROM {_SPACE}.fct_country_year GROUP BY ALL ORDER BY 1, 2",
                "chart": {"type": "area", "x": "year", "y": ["launches"], "series": "country", "stacked": True},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "What is in orbit at the end of each year",
                "sql": "SELECT make_date(year, 1, 1) AS year, kind, in_orbit "
                f"FROM {_SPACE}.fct_orbit_year ORDER BY 1, 2",
                "chart": {"type": "area", "x": "year", "y": ["in_orbit"], "series": "kind", "stacked": True},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Where rockets start: launches into orbit since 1957",
                "sql": f"SELECT launch_site AS place, latitude, longitude, launches FROM {_SPACE}.dim_site "
                "WHERE latitude IS NOT NULL ORDER BY launches DESC",
                "chart": {"type": "map", "places": "points", "x": "place", "y": ["launches"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Rockets with the most launches in the last two years",
                "sql": f"SELECT rocket_family, count(*) AS launches FROM {_SPACE}.fct_launch "
                f"WHERE year >= (SELECT max(year) - 1 FROM {_SPACE}.fct_launch) GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "rocket_family", "y": ["launches"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Satellites that work, by name",
                "sql": f"SELECT series, count(*) AS satellites FROM {_SPACE}.fct_object WHERE is_active "
                "AND series IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 12",
                "chart": {"type": "bar", "x": "series", "y": ["satellites"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "The country above: launches in a year",
                "sql": f"SELECT make_date(year, 1, 1) AS year, successes, failures FROM {_SPACE}.fct_country_year "
                "WHERE country = $country ORDER BY 1",
                "chart": {"type": "bar", "x": "year", "y": ["successes", "failures"], "stacked": True},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Countries in space",
                "sql": "SELECT country, launches, launches_this_year, launches_last_year, success_pct, "
                f"satellites_ever, active_satellites, debris_in_orbit, first_satellite FROM {_SPACE}.fct_country "
                "ORDER BY active_satellites DESC, launches DESC, country",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 6, "h": 7},
            },
            {
                "title": "The newest launches",
                "sql": "SELECT launch_date, mission, rocket, launch_site, operator, country, result, satellites "
                f"FROM {_SPACE}.fct_launch ORDER BY launch_date DESC, launch_id DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 20, "w": 6, "h": 7},
            },
        ],
    },
    "population": {
        "title": "Population of the world to 2100",
        "pipeline": "population_medallion",
        "description": "People of the world and of every country since 1950, the forecast to 2100 with its limits, "
        "births, deaths and ages, from the United Nations (needs population_medallion).",
        "parameters": [{"name": "country", "type": "string", "label": "Country, such as Japan", "default": "Nigeria"}],
        "widgets": [
            {
                "title": "People in the world this year",
                "sql": "SELECT format('{:.2f} billion', population_now / 1e9) AS people "
                f"FROM {_PEOPLE}.fct_area WHERE kind = 'world'",
                "chart": {"type": "kpi", "y": ["people"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "The most people",
                "sql": "SELECT format('{:.2f} billion in {}', peak_population / 1e9, peak_year) AS most "
                f"FROM {_PEOPLE}.fct_area WHERE kind = 'world'",
                "chart": {"type": "kpi", "y": ["most"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Children per woman",
                "sql": f"SELECT round(births_per_woman, 2) AS children FROM {_PEOPLE}.fct_area WHERE kind = 'world'",
                "chart": {"type": "kpi", "y": ["children"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Countries past their peak",
                "sql": f"SELECT count(*) AS countries FROM {_PEOPLE}.fct_area WHERE kind = 'country' AND is_past_peak",
                "chart": {"type": "kpi", "y": ["countries"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "World: people in billions, with the limits of the forecast (95%)",
                "sql": "SELECT make_date(year, 1, 1) AS year, population / 1e9 AS people, "
                "population_low_95 / 1e9 AS low, population_high_95 / 1e9 AS high "
                f"FROM {_PEOPLE}.fct_area_year WHERE kind = 'world' ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["people", "low", "high"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "The country above: people in millions, with the limits (95%)",
                "sql": "SELECT make_date(year, 1, 1) AS year, population / 1e6 AS people, "
                "population_low_95 / 1e6 AS low, population_high_95 / 1e6 AS high "
                f"FROM {_PEOPLE}.fct_area_year WHERE kind = 'country' AND area = $country ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["people", "low", "high"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "The country above: births and deaths in a year",
                "sql": f"SELECT make_date(year, 1, 1) AS year, births, deaths FROM {_PEOPLE}.fct_area_year "
                "WHERE kind = 'country' AND area = $country ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["births", "deaths"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "The country above: ages now and in 2050 (% of people)",
                "sql": "SELECT age_group, max(pct) FILTER (year = year(current_date)) AS now, "
                f"max(pct) FILTER (year = 2050) AS in_2050 FROM {_PEOPLE}.fct_age_year "
                "WHERE kind = 'country' AND area = $country GROUP BY age_from, age_group ORDER BY age_from",
                "chart": {"type": "bar", "x": "age_group", "y": ["now", "in_2050"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Countries with the most people in 2050 (millions)",
                "sql": f"SELECT area, population_2050 / 1e6 AS in_2050 FROM {_PEOPLE}.fct_area "
                "WHERE kind = 'country' ORDER BY rank_2050 LIMIT 12",
                "chart": {"type": "bar", "x": "area", "y": ["in_2050"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "The world in 2100, if births change (billions)",
                "sql": f"SELECT scenario, population / 1e9 AS people FROM {_PEOPLE}.fct_scenario_year "
                "WHERE kind = 'world' AND year = 2100 ORDER BY 2",
                "chart": {"type": "bar", "x": "scenario", "y": ["people"]},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Countries by people",
                "sql": "SELECT area, population_now, population_2050, change_to_2050_pct, peak_year, "
                "more_deaths_than_births_from, round(births_per_woman, 2) AS births_per_woman, "
                "round(median_age, 1) AS median_age, aged_65_pct, aged_65_pct_2050 "
                f"FROM {_PEOPLE}.fct_area WHERE kind = 'country' ORDER BY rank_now",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 7},
            },
        ],
    },
    "planet": {
        "title": "How the planet changes",
        "pipeline": "planet_medallion",
        "description": "Temperature of the planet since 1850, CO2 and methane in the air, sea ice and sea level, from "
        "NOAA and the National Snow and Ice Data Center (needs planet_medallion).",
        "parameters": [],
        "widgets": [
            {
                "title": "Last 10 years, over 1850-1900",
                "sql": "SELECT format('{:.2f} °C', arg_max(mean_10y_c, year)) AS warmer "
                f"FROM {_PLANET}.fct_year WHERE is_whole",
                "chart": {"type": "kpi", "y": ["warmer"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Warmest year since 1850",
                "sql": "SELECT format('{} ({:.2f} °C)', year, warmer_than_1850_1900_c) AS warmest "
                f"FROM {_PLANET}.fct_year WHERE warmest_rank = 1",
                "chart": {"type": "kpi", "y": ["warmest"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "CO2 in the air now",
                "sql": "SELECT format('{:.0f} ppm', arg_max(without_seasons, month)) AS co2 "
                f"FROM {_PLANET}.fct_gas_month WHERE zone_code = 'mauna_loa'",
                "chart": {"type": "kpi", "y": ["co2"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Arctic summer ice since 1979-88",
                "sql": "SELECT format('{:.0f}%', 100 * (avg(extent_million_km2) FILTER (year > last - 10) "
                "/ avg(extent_million_km2) FILTER (year <= 1988) - 1)) AS change FROM (SELECT *, max(year) OVER () "
                f"AS last FROM {_PLANET}.fct_sea_ice_month WHERE sea = 'Arctic' AND month(month) = 9)",
                "chart": {"type": "kpi", "y": ["change"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Temperature of the planet against 1850 to 1900 (°C)",
                "sql": "SELECT make_date(year, 1, 1) AS year, warmer_than_1850_1900_c AS of_the_year, "
                f"mean_10y_c AS mean_of_10_years FROM {_PLANET}.fct_year WHERE is_whole ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["of_the_year", "mean_of_10_years"]},
                "position": {"x": 0, "y": 2, "w": 8, "h": 6},
            },
            {
                "title": "Last 10 years by zone (°C)",
                "sql": f"SELECT split_part(z.zone, ' (', 1) AS zone, mean_10y_c AS warmer_c "
                f"FROM {_PLANET}.fct_temperature_year t JOIN {_PLANET}.dim_zone z USING (zone_code) "
                "WHERE z.kind = 'belt' AND t.is_whole "
                "QUALIFY t.year = max(t.year) OVER () ORDER BY z.latitude_from",
                "chart": {"type": "bar", "x": "zone", "y": ["warmer_c"]},
                "position": {"x": 8, "y": 2, "w": 4, "h": 6},
            },
            {
                "title": "CO2 in the air on Mauna Loa (ppm)",
                "sql": f"SELECT month, amount AS measured, without_seasons FROM {_PLANET}.fct_gas_month "
                "WHERE zone_code = 'mauna_loa' ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["measured", "without_seasons"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Methane in the air (ppb)",
                "sql": f"SELECT month, amount AS measured, without_seasons FROM {_PLANET}.fct_gas_month "
                "WHERE gas = 'CH4' ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["measured", "without_seasons"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Sea ice in its lowest month (million km²)",
                "sql": "SELECT make_date(year, 1, 1) AS year, arctic_ice_september_million_km2 AS arctic_september, "
                f"antarctic_ice_february_million_km2 AS antarctic_february FROM {_PLANET}.fct_year "
                "WHERE year >= 1979 ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["arctic_september", "antarctic_february"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Level of the oceans against 1993 (mm)",
                "sql": f"SELECT month, rise_since_1993_mm FROM {_PLANET}.fct_sea_level_month ORDER BY 1",
                "chart": {"type": "line", "x": "month", "y": ["rise_since_1993_mm"]},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "The last 15 years",
                "sql": "SELECT year, is_whole, warmer_than_1850_1900_c, warmest_rank, land_warmer_c, ocean_warmer_c, "
                f"arctic_warmer_c, co2_ppm, methane_ppb, sea_level_rise_since_1993_mm FROM {_PLANET}.fct_year "
                "ORDER BY year DESC LIMIT 15",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 6},
            },
        ],
    },
    "state-profiles": {
        "title": "US state profiles",
        "pipeline": "state_profiles",
        "description": "People, incomes, rent, jobs, health, safety and climate of every US state together, from the "
        "other pipelines (needs state_profiles, which needs us_counties_medallion).",
        "parameters": [],
        "widgets": [
            {
                "title": "Household income in the state in the middle",
                "sql": f"SELECT format('{{:,.0f}} USD', median) AS income FROM {_STATES}.dim_figure "
                "WHERE figure = 'household_income_usd'",
                "chart": {"type": "kpi", "y": ["income"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Rent a month in the state in the middle",
                "sql": f"SELECT format('{{:,.0f}} USD', median) AS rent FROM {_STATES}.dim_figure "
                "WHERE figure = 'rent_usd'",
                "chart": {"type": "kpi", "y": ["rent"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Figures for each state",
                "sql": f"SELECT count(*) AS figures FROM {_STATES}.dim_figure",
                "chart": {"type": "kpi", "y": ["figures"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Mean percentile where one end is better (0 to 100)",
                "sql": f"{_STATES_GOOD} SELECT state_code, state, round(score, 1) AS score FROM good ORDER BY 1",
                "chart": {"type": "map", "middle": 50, "places": "us_states", "x": "state_code", "y": ["score"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "The same as a list",
                "sql": f"{_STATES_GOOD} SELECT state, round(score, 1) AS score, "
                "p.household_income_usd::BIGINT AS household_income_usd, round(p.poor_pct, 1) AS poor_pct, "
                "p.rent_usd::BIGINT AS rent_usd, p.population::BIGINT AS population "
                f"FROM good JOIN {_STATES}.fct_state_profile p USING (state_code, state) ORDER BY 2 DESC, 1",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "What each state is first and last in",
                "sql": "SELECT state, split_part(standing, ' ', 1) AS place, title, "
                f"round(value, 1) AS value, unit FROM {_STATES}.fct_state_figure "
                "WHERE standing NOT LIKE 'number%' ORDER BY 1, 2, 3",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Income of a household (USD a year) and value of a home (USD)",
                "sql": "SELECT state, household_income_usd::BIGINT AS income, home_value_usd::BIGINT AS home_value "
                f"FROM {_STATES}.fct_state_profile WHERE household_income_usd IS NOT NULL ORDER BY population DESC",
                "chart": {"type": "scatter", "x": "income", "y": ["home_value"]},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Which state is most like which",
                "sql": "SELECT state, similar_name AS most_like, difference, figures "
                f"FROM {_STATES}.fct_similar_state WHERE place_in_list = 1 ORDER BY 1",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 6, "h": 7},
            },
            {
                "title": "What the figures are",
                "sql": "SELECT title, unit, round(median, 1) AS middle_state, year, states, pipeline "
                f"FROM {_STATES}.dim_figure ORDER BY topic, title",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 16, "w": 6, "h": 7},
            },
        ],
    },
    "country-profiles": {
        "title": "Country profiles",
        "pipeline": "country_profiles",
        "description": "People, economy, spending, debts, electricity, CO2, AI models, war, ages and satellites of "
        "every country of the world together, from the other pipelines (needs country_profiles, which needs "
        "countries_medallion).",
        "parameters": [],
        "widgets": [
            {
                "title": "Countries",
                "sql": f"SELECT count(*) AS countries FROM {_NATIONS}.fct_country_profile",
                "chart": {"type": "kpi", "y": ["countries"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Output for each person in the middle country",
                "sql": f"SELECT format('{{:,.0f}} dollars', median) AS output FROM {_NATIONS}.dim_figure "
                "WHERE figure = 'gdp_per_person_ppp'",
                "chart": {"type": "kpi", "y": ["output"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Life expectancy in the middle country",
                "sql": f"SELECT format('{{:.1f}} years', median) AS years FROM {_NATIONS}.dim_figure "
                "WHERE figure = 'life_expectancy_years'",
                "chart": {"type": "kpi", "y": ["years"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Highest mean percentile where one end is better (0 to 100)",
                "sql": f"{_NATIONS_GOOD} SELECT p.country_name, round(g.score, 1) AS score, g.figures, "
                "round(p.gdp_per_person_ppp) AS output_per_person, round(p.life_expectancy_years, 1) AS life_years "
                f"FROM good g JOIN {_NATIONS}.fct_country_profile p USING (country_code) "
                "WHERE p.population >= 1000000 ORDER BY 2 DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Mean percentile of every country (0 to 100)",
                "sql": f"{_NATIONS_GOOD} SELECT p.country_code, p.country_name, round(g.score, 1) AS score "
                f"FROM good g JOIN {_NATIONS}.fct_country_profile p USING (country_code) ORDER BY 1",
                "chart": {"type": "map", "middle": 50, "x": "country_code", "y": ["score"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Output for each person (dollars) and CO2 for each person (tonnes)",
                "sql": "SELECT country_name, round(gdp_per_person_ppp) AS output_per_person, "
                f"round(co2_per_person_tonnes, 1) AS co2_tonnes FROM {_NATIONS}.fct_country_profile "
                "WHERE gdp_per_person_ppp IS NOT NULL AND co2_per_person_tonnes IS NOT NULL "
                "ORDER BY population DESC, 1",
                "chart": {"type": "scatter", "x": "output_per_person", "y": ["co2_tonnes"]},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Large countries most like another one",
                "sql": "SELECT s.country_name, s.similar_name AS most_like, s.difference, s.figures "
                f"FROM {_NATIONS}.fct_similar_country s JOIN {_NATIONS}.fct_country_profile p USING (country_code) "
                "WHERE s.place_in_list = 1 ORDER BY p.population DESC, 1 LIMIT 60",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "What the figures are",
                "sql": "SELECT title, unit, round(median, 1) AS middle_country, first_year, last_year, countries, "
                f"pipeline FROM {_NATIONS}.dim_figure ORDER BY topic, title",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 12, "h": 7},
            },
        ],
    },
    "company-profiles": {
        "title": "US company profiles",
        "pipeline": "company_profiles",
        "description": "Size, growth, profit, debts, trading, insiders and bad news of every US listed company "
        "together, from the other pipelines (needs company_profiles, which needs filings_medallion).",
        "parameters": [],
        "widgets": [
            {
                "title": "Companies",
                "sql": f"SELECT format('{{:,}}', count(*)) AS companies FROM {_PROFILES}.fct_company_profile",
                "chart": {"type": "kpi", "y": ["companies"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Sales of the company in the middle",
                "sql": f"SELECT format('{{:,.0f}} million USD', median / 1e6) AS sales FROM {_PROFILES}.dim_figure "
                "WHERE figure = 'revenue_usd'",
                "chart": {"type": "kpi", "y": ["sales"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Companies that made a profit",
                "sql": "SELECT format('{:.0f}%', 100.0 * count(*) FILTER (value > 0) / nullif(count(*), 0)) AS share "
                f"FROM {_PROFILES}.fct_company_figure WHERE figure = 'net_margin_pct'",
                "chart": {"type": "kpi", "y": ["share"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Large companies with good figures (0 to 100)",
                "sql": f"{_PROFILES_GOOD} SELECT p.company, round(g.score, 1) AS score, g.figures, "
                "round(p.net_margin_pct, 1) AS net_margin_pct, round(p.revenue_growth_pct, 1) AS growth_pct, "
                "round(p.revenue_usd / 1e9, 1) AS sales_billion_usd "
                f"FROM good g JOIN {_PROFILES}.fct_company_profile p USING (company_id) "
                "WHERE p.revenue_usd >= 10e9 ORDER BY 2 DESC, 1 LIMIT 25",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Growth and profit of the largest companies (%)",
                "sql": "SELECT company, round(revenue_growth_pct, 1) AS growth, round(net_margin_pct, 1) AS profit "
                f"FROM {_PROFILES}.fct_company_profile WHERE net_margin_pct IS NOT NULL "
                "AND revenue_growth_pct IS NOT NULL ORDER BY revenue_usd DESC, 1 LIMIT 300",
                "chart": {"type": "scatter", "x": "growth", "y": ["profit"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 7},
            },
            {
                "title": "Large companies most like another one",
                "sql": "SELECT s.company, s.similar_name AS most_like, s.similar_industry AS its_industry, "
                f"s.difference FROM {_PROFILES}.fct_similar_company s "
                f"JOIN {_PROFILES}.fct_company_profile p USING (company_id) "
                "WHERE s.place_in_list = 1 ORDER BY p.revenue_usd DESC NULLS LAST, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "Bad news in the last 12 months",
                "sql": "SELECT company, bad_news_1y::INT AS reports, round(insiders_net_usd / 1e6, 1) "
                f"AS insiders_net_million_usd FROM {_PROFILES}.fct_company_profile WHERE bad_news_1y > 0 "
                "ORDER BY 2 DESC, revenue_usd DESC NULLS LAST, 1 LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 9, "w": 6, "h": 7},
            },
            {
                "title": "What the figures are",
                "sql": "SELECT title, unit, round(median, 1) AS middle_company, year, companies, pipeline "
                f"FROM {_PROFILES}.dim_figure ORDER BY topic, title",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 16, "w": 12, "h": 6},
            },
        ],
    },
    "fund-holdings": {
        "title": "What large investors hold",
        "pipeline": "holders_medallion",
        "description": "Which US shares funds, banks and other large investors hold, and what they bought and sold in "
        "the newest quarter, from their reports to the SEC (needs the holders_medallion pipeline).",
        "parameters": [
            {
                "name": "investor",
                "type": "string",
                "label": "Investor, such as Berkshire Hathaway",
                "default": "Berkshire Hathaway",
            },
        ],
        "widgets": [
            {
                "title": "End of the quarter",
                "sql": f"SELECT strftime({_HOLDERS_NOW}, '%d %b %Y') AS quarter_end",
                "chart": {"type": "kpi", "y": ["quarter_end"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Large investors",
                "sql": "SELECT count(*) AS investors FROM lakehouse.gld_holders.fct_manager_quarter "
                f"WHERE period_end = {_HOLDERS_NOW}",
                "chart": {"type": "kpi", "y": ["investors"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "This investor (bn $)",
                "sql": f"SELECT round(sum(f.value_usd) / 1e9, 1) AS billions {_HOLDER}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Its ten largest (%)",
                "sql": "SELECT round(100 * sum(v) FILTER (n <= 10) / sum(v), 1) AS percent FROM ("
                f"SELECT f.value_usd AS v, row_number() OVER (ORDER BY f.value_usd DESC) AS n {_HOLDER})",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Largest holdings of this investor (bn $)",
                "sql": f"SELECT s.issuer, round(sum(f.value_usd) / 1e9, 2) AS billions {_HOLDER} "
                "GROUP BY 1 ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "issuer", "y": ["billions"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "What this investor bought and sold",
                "sql": "SELECT f.change, round(f.change_pct, 1) AS change_pct, "
                "round(f.change_shares) AS change_shares, "
                f"round(f.value_usd / 1e6) AS million_usd, s.issuer {_HOLDER} AND f.change IN ('New', 'More', 'Less', "
                "'Sold') ORDER BY f.value_usd DESC LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Where the money is managed: states (bn $)",
                "sql": "SELECT m.state_code, round(sum(f.value_usd) / 1e9, 1) AS billions "
                "FROM lakehouse.gld_holders.fct_manager_quarter f "
                "JOIN lakehouse.gld_holders.dim_manager m USING (manager_id) "
                f"WHERE f.period_end = {_HOLDERS_NOW} AND m.state_code IS NOT NULL GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["billions"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Outside the United States (bn $)",
                "sql": "SELECT m.country_code, round(sum(f.value_usd) / 1e9, 1) AS billions "
                "FROM lakehouse.gld_holders.fct_manager_quarter f "
                "JOIN lakehouse.gld_holders.dim_manager m USING (manager_id) "
                f"WHERE f.period_end = {_HOLDERS_NOW} AND m.country_code <> 'USA' GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "countries", "x": "country_code", "y": ["billions"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Most investors bought",
                "sql": "SELECT f.buyers - f.sellers AS more_buyers, f.buyers, f.sellers, f.holders, "
                f"round(f.value_usd / 1e9, 1) AS billions, s.issuer {_HELD} AND f.holders >= 100 "
                "ORDER BY 1 DESC LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "Most investors sold",
                "sql": "SELECT f.sellers - f.buyers AS more_sellers, f.buyers, f.sellers, f.holders, "
                f"round(f.value_usd / 1e9, 1) AS billions, s.issuer {_HELD} AND f.holders >= 100 "
                "ORDER BY 1 DESC LIMIT 30",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 14, "w": 6, "h": 6},
            },
            {
                "title": "The largest investors",
                "sql": "SELECT f.size_rank, round(f.value_usd / 1e9) AS billions, "
                "round(f.change_pct, 1) AS change_pct, f.positions, "
                "round(f.top10_pct, 1) AS top10_pct, m.country, m.name "
                "FROM lakehouse.gld_holders.fct_manager_quarter f "
                "JOIN lakehouse.gld_holders.dim_manager m USING (manager_id) "
                f"WHERE f.period_end = {_HOLDERS_NOW} ORDER BY 1 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 20, "w": 12, "h": 6},
            },
        ],
    },
    "insider-trades": {
        "title": "What insiders buy and sell",
        "pipeline": "insiders_medallion",
        "description": "What directors, officers and large owners of US companies buy and sell of their own company at "
        "the market, from their reports to the SEC (needs the insiders_medallion pipeline).",
        "parameters": [
            {"name": "ticker", "type": "string", "label": "Ticker symbol, such as NVDA", "default": "NVDA"},
        ],
        "widgets": [
            {
                "title": "Newest month",
                "sql": f"SELECT strftime({_INSIDER_MONTH}, '%b %Y') AS month",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Directors and officers bought",
                "sql": f"SELECT '$' || round(bought_usd / 1e6) || ' million' AS bought {_INSIDERS_NOW}",
                "chart": {"type": "kpi", "y": ["bought"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Directors and officers sold",
                "sql": f"SELECT '$' || round(sold_usd / 1e9, 1) || ' billion' AS sold {_INSIDERS_NOW}",
                "chart": {"type": "kpi", "y": ["sold"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Buyers of 100 who traded",
                "sql": f"SELECT round(buyers_pct) AS buyers {_INSIDERS_NOW}",
                "chart": {"type": "kpi", "y": ["buyers"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Directors and officers who bought, of 100",
                "sql": f"SELECT month_end, round(buyers_pct, 1) AS buyers FROM {_INSIDERS}.fct_market_month "
                "WHERE who = 'Directors and officers' ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["buyers"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Sold by month, with and without a plan ($ bn)",
                "sql": "SELECT month_end, round(sold_by_plan_usd / 1e9, 2) AS by_a_plan, "
                "round((sold_usd - sold_by_plan_usd) / 1e9, 2) AS without_a_plan "
                f"FROM {_INSIDERS}.fct_market_month WHERE who = 'Directors and officers' ORDER BY 1",
                "chart": {"type": "area", "x": "month_end", "y": ["by_a_plan", "without_a_plan"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "Where most insiders bought, last 3 months",
                "sql": "SELECT company, ticker, count(DISTINCT insider_id) AS buyers, "
                f"round(sum(value_usd) / 1e6, 2) AS million_usd {_INSIDER_TRADES} AND kind = 'Bought' "
                "GROUP BY 1, 2 HAVING count(DISTINCT insider_id) > 1 ORDER BY 3 DESC, 4 DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Largest purchases, last 3 months",
                "sql": "SELECT company, insider, coalesce(title, role) AS role, round(sum(value_usd) / 1e6, 2) AS "
                f"million_usd, max(trade_date) AS last_day {_INSIDER_TRADES} AND kind = 'Bought' "
                "AND value_usd IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "This company by month ($ million)",
                "sql": "SELECT month_end, round(sum(bought_usd) / 1e6, 2) AS bought, round(sum(sold_usd) / 1e6, 2) AS "
                f"sold FROM {_INSIDERS}.fct_company_month WHERE ticker = upper($ticker) GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "month_end", "y": ["bought", "sold"]},
                "position": {"x": 0, "y": 15, "w": 6, "h": 7},
            },
            {
                "title": "Newest trades at this company",
                "sql": "SELECT trade_date, insider, kind, round(shares) AS shares, price_usd, "
                f"round(change_pct, 1) AS change_pct FROM {_INSIDERS}.fct_trade "
                "WHERE ticker = upper($ticker) ORDER BY 1 DESC, 2, 3 LIMIT 100",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 15, "w": 6, "h": 7},
            },
        ],
    },
    "private-offerings": {
        "title": "Who raises private money",
        "pipeline": "offerings_medallion",
        "description": "Startups, funds and other companies that raise money in the USA without a public offering, by "
        "industry, state and month, from their notices to the SEC (needs the offerings_medallion pipeline).",
        "parameters": [
            {"name": "sector", "type": "string", "label": "Sector, such as Technology", "default": "Technology"},
        ],
        "widgets": [
            {
                "title": "Newest month",
                "sql": f"SELECT strftime({_OFFERING_MONTH}, '%b %Y') AS month",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "New offerings of companies",
                "sql": f"SELECT sum(new_offerings) AS offerings {_OFFERINGS_NOW} AND who = 'Companies'",
                "chart": {"type": "kpi", "y": ["offerings"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Raised by them",
                "sql": f"SELECT '$' || round(sum(raised_usd) / 1e9, 1) || ' billion' AS raised {_OFFERINGS_NOW} "
                "AND who = 'Companies'",
                "chart": {"type": "kpi", "y": ["raised"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Raised by new funds",
                "sql": f"SELECT '$' || round(sum(raised_usd) / 1e9, 1) || ' billion' AS raised {_OFFERINGS_NOW} "
                "AND who = 'Funds'",
                "chart": {"type": "kpi", "y": ["raised"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Raised by new offerings of companies ($ bn)",
                "sql": f"SELECT month_end, round(sum(raised_usd) / 1e9, 2) AS raised FROM {_OFFERINGS}.fct_month "
                "WHERE who = 'Companies' GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "month_end", "y": ["raised"]},
                "position": {"x": 0, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "New offerings of companies, 12 months ($ bn)",
                "sql": "SELECT state_code, round(sum(raised_usd) / 1e9, 2) AS raised "
                f"FROM {_OFFERINGS}.fct_state_month "
                f"WHERE who = 'Companies' AND {_OFFERING_YEAR} GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "map", "places": "us_states", "x": "state_code", "y": ["raised"]},
                "position": {"x": 6, "y": 2, "w": 6, "h": 6},
            },
            {
                "title": "The same by sector, 12 months ($ billion)",
                "sql": f"SELECT sector, round(sum(raised_usd) / 1e9, 2) AS raised FROM {_OFFERINGS}.fct_month "
                f"WHERE who = 'Companies' AND {_OFFERING_YEAR} GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "sector", "y": ["raised"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "New funds each month, by kind",
                "sql": "SELECT last_day(filed_on) AS month_end, count(*) FILTER (WHERE fund_kind LIKE 'Venture%') AS "
                "venture_capital, count(*) FILTER (WHERE fund_kind LIKE 'Private%') AS private_equity, "
                "count(*) FILTER (WHERE fund_kind LIKE 'Hedge%') AS hedge "
                f"FROM {_OFFERINGS}.fct_notice WHERE who = 'Funds' AND NOT is_amendment GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["venture_capital", "private_equity", "hedge"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 7},
            },
            {
                "title": "Largest in this sector, last 3 months",
                "sql": "SELECT company, city, state, round(sum(raised_usd) / 1e6, 1) AS million_usd, max(investors) AS "
                f"investors, max(filed_on) AS last_notice {_OFFERING_NOTICES} AND sector = $sector "
                "AND raised_usd > 0 GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 15, "w": 12, "h": 7},
            },
        ],
    },
    "stock-trading": {
        "title": "How US stocks are traded",
        "pipeline": "trading_medallion",
        "description": "The most traded US stocks and funds, cancelled and hidden orders, and small trades, from the "
        "SEC (needs the trading_medallion pipeline). At the exchanges only, and without prices.",
        "parameters": [
            {"name": "ticker", "type": "string", "label": "Ticker symbol, such as NVDA", "default": "NVDA"},
        ],
        "widgets": [
            {
                "title": "Newest month",
                "sql": f"SELECT strftime({_TRADED_MONTH}, '%b %Y') AS month",
                "chart": {"type": "kpi", "y": ["month"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Shares a day (bn)",
                "sql": "SELECT round(sum(shares_traded) / count(DISTINCT trade_date) / 1e9, 2) AS billions "
                f"FROM lakehouse.gld_trading.fct_market_day WHERE last_day(trade_date) = {_TRADED_MONTH}",
                "chart": {"type": "kpi", "y": ["billions"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Cancelled for each trade",
                "sql": "SELECT round(avg(cancels_per_trade), 1) AS cancels FROM lakehouse.gld_trading.fct_market_day "
                f"WHERE kind = 'Stock' AND last_day(trade_date) = {_TRADED_MONTH}",
                "chart": {"type": "kpi", "y": ["cancels"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Hidden trades (%)",
                "sql": "SELECT round(avg(hidden_trades_pct), 1) AS percent FROM lakehouse.gld_trading.fct_market_day "
                f"WHERE kind = 'Stock' AND last_day(trade_date) = {_TRADED_MONTH}",
                "chart": {"type": "kpi", "y": ["percent"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Shares traded by day (bn)",
                "sql": "SELECT trade_date, round(sum(shares_traded) FILTER (kind = 'Stock') / 1e9, 2) AS stocks, "
                "round(sum(shares_traded) FILTER (kind = 'Fund') / 1e9, 2) AS funds "
                "FROM lakehouse.gld_trading.fct_market_day GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "trade_date", "y": ["stocks", "funds"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 6},
            },
            {
                "title": "Most traded stocks (million a day)",
                "sql": f"SELECT f.ticker, round(f.shares_traded_per_day / 1e6, 1) AS millions {_TRADED} "
                "AND s.kind = 'Stock' ORDER BY 2 DESC LIMIT 15",
                "chart": {"type": "bar", "x": "ticker", "y": ["millions"]},
                "position": {"x": 0, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "Most traded funds (million a day)",
                "sql": f"SELECT f.ticker, round(f.shares_traded_per_day / 1e6, 1) AS millions {_TRADED} "
                "AND s.kind = 'Fund' ORDER BY 2 DESC LIMIT 15",
                "chart": {"type": "bar", "x": "ticker", "y": ["millions"]},
                "position": {"x": 6, "y": 8, "w": 6, "h": 6},
            },
            {
                "title": "This stock by month (million shares a day)",
                "sql": "SELECT month_end, round(shares_traded_per_day / 1e6, 1) AS millions "
                "FROM lakehouse.gld_trading.fct_security_month WHERE ticker = upper($ticker) ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["millions"]},
                "position": {"x": 0, "y": 14, "w": 6, "h": 5},
            },
            {
                "title": "This stock: small and hidden trades (%)",
                "sql": "SELECT month_end, round(odd_lot_trades_pct, 1) AS odd_lots, "
                "round(hidden_trades_pct, 1) AS hidden "
                "FROM lakehouse.gld_trading.fct_security_month WHERE ticker = upper($ticker) ORDER BY 1",
                "chart": {"type": "line", "x": "month_end", "y": ["odd_lots", "hidden"]},
                "position": {"x": 6, "y": 14, "w": 6, "h": 5},
            },
            {
                "title": "Stocks with much more trading than a month before",
                "sql": "SELECT f.ticker, round(f.change_1m_pct) AS change_1m_pct, "
                "round(f.change_1y_pct) AS change_1y_pct, "
                "round(f.shares_traded_per_day / 1e6, 2) AS million_shares_a_day, "
                f"round(f.shares_per_trade) AS shares_per_trade, s.name {_TRADED} AND s.kind = 'Stock' "
                "AND f.shares_traded_per_day > 1e6 AND f.change_1m_pct IS NOT NULL ORDER BY 2 DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 19, "w": 12, "h": 6},
            },
        ],
    },
    "farm-goods": {
        "title": "Farm goods of the world",
        "pipeline": "agriculture_medallion",
        "description": "Who grows, sells and stores what, from the US Department of Agriculture "
        "(needs the agriculture_medallion pipeline).",
        "parameters": [
            {"name": "product", "type": "string", "label": "Product, such as Corn or Wheat", "default": "Corn"},
            {"name": "year", "type": "integer", "label": "Market year", "default": 2025},
        ],
        "widgets": [
            {
                "title": "World production (million tonnes)",
                "sql": "SELECT round(sum(f.production_t) / 1e6, 1) AS million_tonnes "
                f"{_FARM} AND f.market_year = $year",
                "chart": {"type": "kpi", "y": ["million_tonnes"]},
                "position": {"x": 0, "y": 0, "w": 6, "h": 2},
            },
            {
                "title": "In store at the end of the year (% of what was used)",
                "sql": "SELECT round(100 * sum(f.ending_stocks_t) / sum(f.domestic_use_t), 1) AS stocks_pct "
                f"{_FARM} AND f.market_year = $year",
                "chart": {"type": "kpi", "y": ["stocks_pct"]},
                "position": {"x": 6, "y": 0, "w": 6, "h": 2},
            },
            {
                "title": "World production and use (million tonnes)",
                "sql": "SELECT f.market_year, round(sum(f.production_t) / 1e6, 1) AS production, "
                f"round(sum(f.domestic_use_t) / 1e6, 1) AS use {_FARM} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "market_year", "y": ["production", "use"]},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Largest producers (% of the world)",
                "sql": f"SELECT c.country_name, round(100 * f.share_of_world_production, 1) AS share_pct {_FARM} "
                "AND f.market_year = $year AND f.production_t > 0 ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country_name", "y": ["share_pct"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Exports minus imports by region (million tonnes)",
                "sql": f"SELECT c.region, round(sum(f.exports_t - f.imports_t) / 1e6, 2) AS net_exports {_FARM} "
                "AND f.market_year = $year GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "region", "y": ["net_exports"]},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Countries (million tonnes)",
                "sql": "SELECT c.country_name, c.region, round(f.production_t / 1e6, 2) AS production, "
                "round(100 * f.production_change, 1) AS change_pct, round(f.production_t_per_ha, 2) AS t_per_ha, "
                "round(f.domestic_use_t / 1e6, 2) AS use, round(f.exports_t / 1e6, 2) AS exports, "
                f"round(f.imports_t / 1e6, 2) AS imports, round(f.ending_stocks_t / 1e6, 2) AS stocks {_FARM} "
                "AND f.market_year = $year ORDER BY f.production_t DESC, f.imports_t DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 12, "w": 12, "h": 6},
            },
        ],
    },
    "food-and-prices": {
        "title": "Harvests, prices and people",
        "needs": ["agriculture_medallion", "commodities_medallion", "countries_medallion"],
        "description": "What the world pays for a harvest and how much of it there is for each person: farm "
        "goods of the US "
        "Department of Agriculture with prices and people of the World Bank "
        "(needs the pipelines agriculture_medallion, commodities_medallion and countries_medallion).",
        "parameters": [
            {"name": "product", "type": "string", "label": "Product, such as Corn or Wheat", "default": "Corn"},
            {"name": "year", "type": "integer", "label": "Market year", "default": 2025},
        ],
        "widgets": [
            {
                "title": "World price (average of 2010 = 100)",
                "sql": "SELECT year(m.month) AS year, round(avg(m.index_2010), 1) AS price "
                "FROM lakehouse.gld_commodities.fct_commodity_month m "
                "JOIN lakehouse.gld_agriculture.dim_product p ON p.price_commodity = m.commodity "
                "WHERE p.product_name = $product AND year(m.month) >= p.first_year GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["price"]},
                "position": {"x": 0, "y": 0, "w": 6, "h": 5},
            },
            {
                "title": "In store at the end of the year (% of what was used)",
                "sql": "SELECT f.market_year AS year, round(100 * sum(f.ending_stocks_t) / sum(f.domestic_use_t), 1) "
                f"AS stocks_pct {_FARM} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "line", "x": "year", "y": ["stocks_pct"]},
                "position": {"x": 6, "y": 0, "w": 6, "h": 5},
            },
            {
                "title": "Harvest for each person (kg, the EU is one row without a place on the map)",
                "sql": "SELECT c.iso3, c.country_name, round(1000 * f.production_t / w.people, 1) AS kg_per_person "
                f"{_FOOD} AND f.production_t > 0 ORDER BY 3 DESC",
                "chart": {"type": "map", "x": "iso3", "y": ["kg_per_person"]},
                "position": {"x": 0, "y": 5, "w": 12, "h": 7},
            },
            {
                "title": "Largest buyers (million tonnes imported minus exported)",
                "sql": "SELECT c.country_name, round((f.imports_t - f.exports_t) / 1e6, 2) AS net_imports "
                f"{_FARM} AND f.market_year = $year AND f.imports_t > f.exports_t ORDER BY 2 DESC LIMIT 12",
                "chart": {"type": "bar", "x": "country_name", "y": ["net_imports"]},
                "position": {"x": 0, "y": 12, "w": 12, "h": 5},
            },
            {
                "title": "Countries",
                "sql": "SELECT c.country_name, round(w.people / 1e6, 1) AS million_people, "
                "round(f.production_t / 1e6, 2) AS million_tonnes, "
                "round(1000 * f.production_t / w.people, 1) AS kg_per_person, "
                "round(1000 * f.domestic_use_t / w.people, 1) AS used_kg_per_person, "
                f"round((f.exports_t - f.imports_t) / 1e6, 2) AS net_exports {_FOOD} "
                "ORDER BY f.production_t DESC, f.domestic_use_t DESC",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 17, "w": 12, "h": 6},
            },
        ],
    },
    "commodities-overview": {
        "title": "Commodity prices",
        "pipeline": "commodities_medallion",
        "description": "Monthly prices of raw materials from the World Bank "
        "(needs the commodities_medallion pipeline).",
        "parameters": [
            {"name": "start_date", "type": "date", "label": "From", "default": "2000-01-01"},
            {"name": "end_date", "type": "date", "label": "To", "default": "2099-12-31"},
            {"name": "commodity_group", "type": "string", "label": "Group (empty = all)", "default": ""},
        ],
        "widgets": [
            {
                "title": "Commodities",
                "sql": f"SELECT count(DISTINCT f.commodity) AS commodities {_COMMODITIES}",
                "chart": {"type": "kpi", "y": ["commodities"]},
                "position": {"x": 0, "y": 0, "w": 6, "h": 2},
            },
            {
                "title": "Newest month",
                "sql": f"SELECT strftime(max(f.month), '%Y-%m') AS newest_month {_COMMODITIES}",
                "chart": {"type": "kpi", "y": ["newest_month"]},
                "position": {"x": 6, "y": 0, "w": 6, "h": 2},
            },
            {
                "title": "Oil, copper, maize and gold (average of 2010 = 100)",
                "sql": f"SELECT f.month, c.commodity_name, round(f.index_2010, 1) AS price_index {_COMMODITIES} "
                "AND f.commodity IN ('crude_oil_wti', 'copper', 'maize', 'gold') ORDER BY 1, 2",
                "chart": {"type": "line", "x": "month", "y": ["price_index"], "series": "commodity_name"},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Average change in a year by group, newest month (%)",
                "sql": f"SELECT c.commodity_group, round(100 * avg(f.change_12m), 1) AS change_pct {_COMMODITIES} "
                "AND f.month = (SELECT max(month) FROM lakehouse.gld_commodities.fct_commodity_month "
                "WHERE month <= $end_date) GROUP BY 1 ORDER BY 2 DESC",
                "chart": {"type": "bar", "x": "commodity_group", "y": ["change_pct"]},
                "position": {"x": 0, "y": 7, "w": 12, "h": 5},
            },
            {
                "title": "Newest price of each commodity",
                "sql": "SELECT c.commodity_name, c.commodity_group, arg_max(f.price, f.month) AS price, c.unit, "
                "round(100 * arg_max(f.change_1m, f.month), 1) AS month_pct, "
                "round(100 * arg_max(f.change_12m, f.month), 1) AS year_pct, strftime(max(f.month), '%Y-%m') AS month "
                f"{_COMMODITIES} GROUP BY ALL ORDER BY 6 DESC NULLS LAST",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 12, "w": 12, "h": 6},
            },
        ],
    },
    "futures-positions": {
        "title": "Futures positions",
        "pipeline": "positions_medallion",
        "description": "Where funds and other traders without a business in the goods bet on a rise or a fall, from "
        "the weekly report of the CFTC (needs the positions_medallion pipeline).",
        "parameters": [
            {"name": "start_date", "type": "date", "label": "From", "default": "2000-01-01"},
            {"name": "end_date", "type": "date", "label": "To", "default": "2099-12-31"},
            {"name": "commodity_group", "type": "string", "label": "Group (empty = all)", "default": ""},
        ],
        "widgets": [
            {
                "title": "Markets in the newest report",
                "sql": f"SELECT count(*) AS markets {_NEWEST}",
                "chart": {"type": "kpi", "y": ["markets"]},
                "position": {"x": 0, "y": 0, "w": 6, "h": 2},
            },
            {
                "title": "Newest report",
                "sql": f"SELECT CAST(max(f.report_date) AS VARCHAR) AS newest_report {_POSITIONS}",
                "chart": {"type": "kpi", "y": ["newest_report"]},
                "position": {"x": 6, "y": 0, "w": 6, "h": 2},
            },
            {
                "title": "Net position of funds in gold, crude oil, corn and shares (% of open contracts)",
                "sql": "SELECT f.report_date, m.market_name, round(100 * f.noncommercial_net_share, 1) AS net_pct "
                f"{_POSITIONS} AND f.market_code IN ('088691', '067651', '002602', '13874+') ORDER BY 1, 2",
                "chart": {"type": "line", "x": "report_date", "y": ["net_pct"], "series": "market_name"},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Biggest net positions now",
                "sql": "SELECT m.market_name, m.commodity_subgroup, "
                "round(100 * f.noncommercial_net_share, 1) AS pct_of_open_contracts, "
                "f.noncommercial_net AS net_contracts, f.noncommercial_net_change AS change "
                f"{_NEWEST} AND NOT m.is_consolidated AND f.traders >= 100 "
                "ORDER BY abs(f.noncommercial_net_share) DESC LIMIT 20",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 7, "w": 12, "h": 5},
            },
            {
                "title": "At the edge of their last three years",
                "sql": "SELECT m.market_name, m.commodity_subgroup, round(100 * f.range_3y) AS place_in_3_years_pct, "
                "f.noncommercial_net AS net_contracts, f.noncommercial_net_change AS change, f.open_interest "
                f"{_NEWEST} AND (f.range_3y >= 0.9 OR f.range_3y <= 0.1) AND f.traders >= 50 "
                "ORDER BY f.open_interest DESC LIMIT 50",
                "chart": {"type": "table"},
                "position": {"x": 0, "y": 12, "w": 12, "h": 5},
            },
        ],
    },
    "crypto-overview": {
        "title": "Crypto overview",
        "pipeline": "crypto_medallion",
        "description": "Prices, volatility, funding rates and open interest of perpetual futures on Hyperliquid "
        "(needs the crypto_medallion pipeline).",
        "parameters": [
            {"name": "start_date", "type": "date", "label": "From", "default": "2000-01-01"},
            {"name": "end_date", "type": "date", "label": "To", "default": "2099-12-31"},
            {"name": "coin", "type": "string", "label": "Coin (empty = all)", "default": ""},
        ],
        "widgets": [
            {
                "title": "Coins",
                "sql": f"SELECT count(DISTINCT coin) AS coins {_CRYPTO}",
                "chart": {"type": "kpi", "y": ["coins"]},
                "position": {"x": 0, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Newest day",
                "sql": f"SELECT CAST(max(trade_date) AS VARCHAR) AS newest_day {_CRYPTO}",
                "chart": {"type": "kpi", "y": ["newest_day"]},
                "position": {"x": 4, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Average volume per day (million USD)",
                "sql": "SELECT round(sum(volume_usd) / count(DISTINCT trade_date) / 1e6) AS volume_musd " + _CRYPTO,
                "chart": {"type": "kpi", "y": ["volume_musd"]},
                "position": {"x": 8, "y": 0, "w": 4, "h": 2},
            },
            {
                "title": "Price since the first day (%)",
                "sql": "SELECT trade_date, coin, round(100 * (close / first_value(close) OVER "
                f"(PARTITION BY coin ORDER BY trade_date) - 1), 2) AS change_pct {_CRYPTO} ORDER BY trade_date, coin",
                "chart": {"type": "line", "x": "trade_date", "y": ["change_pct"], "series": "coin"},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Average funding rate for a year (%)",
                "sql": "SELECT coin, round(100 * sum(funding_rate) / sum(funding_hours) * 24 * 365, 2) AS yearly_pct "
                f"{_CRYPTO} AND funding_hours > 0 GROUP BY coin ORDER BY 2 DESC LIMIT 20",
                "chart": {"type": "bar", "x": "coin", "y": ["yearly_pct"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Coins on their newest day",
                "sql": "SELECT coin, max(trade_date) AS newest_day, arg_max(close, trade_date) AS close, "
                "round(100 * arg_max(volatility_30d, trade_date), 1) AS volatility_pct, "
                f"round(avg(volume_usd) / 1e6, 1) AS volume_musd {_CRYPTO} GROUP BY coin ORDER BY 5 DESC",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Open interest (million USD)",
                "sql": f"SELECT coin, round(open_interest_usd / 1e6, 1) AS open_interest_musd {_CRYPTO_NOW} "
                "ORDER BY open_interest_usd DESC LIMIT 15",
                "chart": {"type": "bar", "x": "coin", "y": ["open_interest_musd"]},
                "position": {"x": 0, "y": 12, "w": 6, "h": 5},
            },
            {
                "title": "Funding for a year by exchange (%)",
                "sql": f"WITH biggest AS (SELECT coin, open_interest_usd, snapshot_date {_CRYPTO_NOW} "
                "ORDER BY open_interest_usd DESC LIMIT 8) SELECT coin, venue, "
                "round(100 * funding_rate_yearly, 2) AS yearly_pct "
                "FROM lakehouse.gld_crypto.fct_venue_funding JOIN biggest USING (coin, snapshot_date) "
                "WHERE funding_rate_yearly IS NOT NULL ORDER BY open_interest_usd DESC, venue",
                "chart": {"type": "bar", "x": "coin", "y": ["yearly_pct"], "series": "venue"},
                "position": {"x": 6, "y": 12, "w": 6, "h": 5},
            },
        ],
    },
    "markets-overview": {
        "title": "Markets overview",
        "pipeline": "markets_medallion",
        "description": "How the euro moved against other currencies, from the real daily rates of the European Central "
        "Bank: changes, daily returns and volatility (needs the markets_medallion pipeline).",
        "parameters": [
            {"name": "start_date", "type": "date", "label": "From", "default": "2000-01-01"},
            {"name": "end_date", "type": "date", "label": "To", "default": "2099-12-31"},
            {"name": "symbol", "type": "string", "label": "Symbol (empty = all)", "default": ""},
        ],
        "widgets": [
            {
                "title": "Symbols",
                "sql": f"SELECT count(DISTINCT symbol) AS symbols FROM {_FEATURES} WHERE {_MARKETS_FILTER}",
                "chart": {"type": "kpi", "y": ["symbols"]},
                "position": {"x": 0, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Trading days",
                "sql": f"SELECT count(DISTINCT trade_date) AS trading_days FROM {_FEATURES} WHERE {_MARKETS_FILTER}",
                "chart": {"type": "kpi", "y": ["trading_days"]},
                "position": {"x": 3, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Rows",
                "sql": f"SELECT count(*) AS row_count FROM {_FEATURES} WHERE {_MARKETS_FILTER}",
                "chart": {"type": "kpi", "y": ["row_count"]},
                "position": {"x": 6, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Average daily return (%)",
                "sql": f"SELECT round(avg(ret_1d) * 100, 4) AS avg_ret_1d_pct FROM {_FEATURES} WHERE {_MARKETS_FILTER}",
                "chart": {"type": "kpi", "y": ["avg_ret_1d_pct"]},
                "position": {"x": 9, "y": 0, "w": 3, "h": 2},
            },
            {
                "title": "Price of the euro in the most traded currencies since the first day (%)",
                "sql": "SELECT trade_date, symbol, round(100 * (close / first_value(close) OVER "
                f"(PARTITION BY symbol ORDER BY trade_date) - 1), 2) AS change_pct "
                f"FROM {_FEATURES} WHERE {_MARKETS_FILTER} AND ($symbol <> '' OR symbol IN ({_MOST_TRADED})) "
                "ORDER BY trade_date, symbol",
                "chart": {"type": "line", "x": "trade_date", "y": ["change_pct"], "series": "symbol"},
                "position": {"x": 0, "y": 2, "w": 12, "h": 5},
            },
            {
                "title": "Daily returns of all symbols (0.5% buckets)",
                "sql": "SELECT round(floor(ret_1d * 200) / 2, 1) AS ret_1d_bucket_pct, count(*) AS observations "
                f"FROM {_FEATURES} WHERE ret_1d IS NOT NULL AND {_MARKETS_FILTER} GROUP BY 1 ORDER BY 1",
                "chart": {"type": "bar", "x": "ret_1d_bucket_pct", "y": ["observations"]},
                "position": {"x": 0, "y": 7, "w": 6, "h": 5},
            },
            {
                "title": "Volatility by symbol",
                "sql": "SELECT symbol, round(avg(vol_20d), 5) AS avg_vol_20d, round(max(vol_20d), 5) AS max_vol_20d, "
                "round(stddev_samp(ret_1d), 5) AS stdev_ret_1d, count(*) AS days "
                f"FROM {_FEATURES} WHERE {_MARKETS_FILTER} GROUP BY symbol ORDER BY avg_vol_20d DESC NULLS LAST",
                "chart": {"type": "table"},
                "position": {"x": 6, "y": 7, "w": 6, "h": 5},
            },
        ],
    },
}
