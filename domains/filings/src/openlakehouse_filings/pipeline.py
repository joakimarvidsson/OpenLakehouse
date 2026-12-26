"""Filings medallion pipeline: yearly and quarterly figures of US listed companies, SEC → Bronze → Silver → Gold
(ADR-0117, ADR-0130, ADR-0148).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_filings.figures_raw``       figures as delivered, as text, with ingestion metadata (append-only)
* ``brz_filings.quarter_figures_raw``       figures of three months as delivered (append-only)
* ``brz_filings.companies_raw``     details of companies as delivered, as JSON (append-only)
* ``brz_filings.filings_raw``       what the largest companies filed, one row for each filing (append-only)
* ``slv_filings.company_figures``   typed figures, one row for each company, figure and period
* ``slv_filings.company_quarter_figures``   the same for figures of three months
* ``slv_filings.companies``         name, ticker, industry and address of the largest companies
* ``slv_filings.filings``           each filing of the largest companies, with its date and form
* ``slv_filings.figure_rejects``    figures that were set aside, with the reason
* ``slv_filings.filing_rejects``    filings that were set aside, with the reason
* ``gld_filings.dim_company``       every company, with its state and region
* ``gld_filings.fct_company_year``  the year of each company; joins to the dimension on ``company_id``
* ``gld_filings.fct_company_quarter``       the quarters of each company; joins in the same way
* ``gld_filings.fct_company_filing``        each filing; joins in the same way
* ``gld_filings.dim_event``         what can happen to a company, such as a new manager or a bankruptcy
* ``gld_filings.fct_company_event`` what happened to each company and when; joins on ``company_id`` and ``item_code``

Companies correct earlier years in later filings. The SEC answers with the newest figure, so a run loads its years again
and replaces them. Quarters have tables of their own, so that an earlier version, which does not know them, still works
on the same data.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import (
    DataQualityError,
    Join,
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.expressions import In
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import BooleanType, DateType, DoubleType, IntegerType, NestedField, StringType, TimestamptzType

from . import source
from .events import EVENTS
from .rules import COMPANY_CONTRACT, EVENT_CONTRACT, FACT_CONTRACT, FILING_CONTRACT, QUARTER_CONTRACT, SILVER_CONTRACT
from .transforms import (
    COMPANIES_SQL,
    DIM_EVENT_SQL,
    DIM_SQL,
    EVENT_FACT_SQL,
    FACT_SQL,
    FIGURES_SQL,
    FILING_FACT_SQL,
    FILINGS_SQL,
    LARGEST_SQL,
    QUARTERS_SQL,
)

BRONZE = "brz_filings.figures_raw"
BRONZE_QUARTERS = "brz_filings.quarter_figures_raw"
BRONZE_COMPANIES = "brz_filings.companies_raw"
BRONZE_FILINGS = "brz_filings.filings_raw"
SILVER = "slv_filings.company_figures"
SILVER_QUARTERS = "slv_filings.company_quarter_figures"
COMPANIES = "slv_filings.companies"
FILINGS = "slv_filings.filings"
FILING_REJECTS = "slv_filings.filing_rejects"
REJECTS = "slv_filings.figure_rejects"
DIM_COMPANY = "gld_filings.dim_company"
FACT = "gld_filings.fct_company_year"
FACT_QUARTER = "gld_filings.fct_company_quarter"
FACT_FILING = "gld_filings.fct_company_filing"
DIM_EVENT = "gld_filings.dim_event"
FACT_EVENT = "gld_filings.fct_company_event"
SOURCE = "https://data.sec.gov/api/xbrl/frames"
SOURCE_COMPANIES = "https://data.sec.gov/submissions"
CREDIT = "Source: US Securities and Exchange Commission, EDGAR"
WATERMARK = "olh.watermark.bronze_ingested_at"
FIRST_YEAR = 2009  # companies started to file figures that programs can read
MAX_YEARS = 20
MAX_DETAILS = 5000
DETAILS_DAYS = 30  # details of a company are asked for again after this time

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_ID: Column = ("company_id", StringType(), "Number of the company at the SEC (CIK), ten digits")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _by(field: int, name: str) -> PartitionSpec:
    return PartitionSpec(PartitionField(source_id=field, field_id=1000, transform=IdentityTransform(), name=name))


_RAW = ("concept", "unit", "frame", "cik", "entity_name", "loc", "accession", "period_start", "period_end", "value")
BRONZE_SCHEMA = _schema([(c, StringType(), "As delivered") for c in _RAW] + [("_source", StringType(), CREDIT), *_META])
BRONZE_COMPANIES_SCHEMA = _schema(
    [
        ("cik", StringType(), "Number of the company at the SEC, ten digits"),
        ("company", StringType(), "Details as delivered, JSON, without the list of filings"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
BRONZE_FILINGS_SCHEMA = _schema(
    [
        ("cik", StringType(), "Number of the company at the SEC, ten digits"),
        *((c, StringType(), "As delivered") for c in source.FILING),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
_FILING_KEY: list[Column] = [
    ("company_id", StringType(), "Which company: joins to dim_company"),
    ("accession", StringType(), "Number of the filing at the SEC"),
]
_FILED: list[Column] = [
    ("filed_on", DateType(), "Day on which the SEC got it"),
    ("reported_on", DateType(), "Day of the event, or the last day of the period that it is about"),
]
_LINK: Column = ("filing_url", StringType(), "The document at the SEC")
FILINGS_SCHEMA = _schema(
    [
        *_FILING_KEY,
        ("form", StringType(), "Form of the SEC, such as 10-K or 8-K"),
        *_FILED,
        ("items", StringType(), "Numbers of the events in a report of events, as delivered"),
        ("description", StringType(), "Description as delivered"),
        _LINK,
        *_META,
    ],
    key=2,
)
FILING_REJECTS_SCHEMA = _schema(
    [
        ("company_id", StringType(), "Company"),
        ("accession", StringType(), "Number as delivered"),
        ("form", StringType(), "Form as delivered"),
        ("filing_date", StringType(), "Date as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        _ID,
        ("concept", StringType(), "Which figure, as the US accounting taxonomy (us-gaap) names it"),
        (
            "frame",
            StringType(),
            "Period as the SEC names it. CY2025: a year, CY2025Q4: a quarter, CY2025Q4I: a day in it",
        ),
        ("calendar_year", IntegerType(), "Calendar year that the period is mostly in"),
        ("unit", StringType(), "USD or USD-per-shares"),
        ("first_day", DateType(), "First day of the period. Empty for figures of a day"),
        ("last_day", DateType(), "Last day of the period"),
        ("amount", DoubleType(), "The figure"),
        ("entity_name", StringType(), "Name of the company in the filing"),
        ("loc", StringType(), "Country, and state after a dash"),
        ("accession", StringType(), "Number of the filing that has the figure"),
        *_META,
    ],
    key=3,
)
COMPANIES_SCHEMA = _schema(
    [
        _ID,
        ("name", StringType(), "Name of the company"),
        ("ticker", StringType(), "First ticker symbol"),
        ("exchange", StringType(), "Exchange of the first ticker symbol"),
        ("sic", StringType(), "Industry code (Standard Industrial Classification)"),
        ("industry", StringType(), "Industry"),
        ("city", StringType(), "City of the business address"),
        ("address_state", StringType(), "State or country of the business address, the SEC's code"),
        ("postal_code", StringType(), "Postal code of the business address"),
        ("incorporated_in", StringType(), "State or country of incorporation, the SEC's code"),
        ("filer_category", StringType(), "Size class at the SEC"),
        *_META,
    ],
    key=1,
)
REJECTS_SCHEMA = _schema(
    [
        ("cik", StringType(), "Company as delivered"),
        ("concept", StringType(), "Which figure"),
        ("frame", StringType(), "Which period"),
        ("value", StringType(), "Figure as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        ("accession", StringType(), "Number of the filing"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("company_id", StringType(), "Number of the company at the SEC (CIK). The key that fct_company_year joins to"),
        ("name", StringType(), "Name of the company"),
        ("ticker", StringType(), "First ticker symbol. Only for companies whose details were loaded"),
        ("exchange", StringType(), "Exchange of the ticker symbol"),
        ("sic", StringType(), "Industry code (Standard Industrial Classification)"),
        ("industry", StringType(), "Industry"),
        ("city", StringType(), "City of the business address, in capitals"),
        ("postal_code", StringType(), "Postal code of the business address"),
        ("state_code", StringType(), "US state of the business address, two letters. Empty outside the US"),
        ("state", StringType(), "US state of the business address"),
        ("region", StringType(), "Region of the US Census Bureau: Northeast, Midwest, South or West"),
        ("country_code", StringType(), "Country of the business address, ISO code"),
        ("incorporated_in", StringType(), "State or country of incorporation, the SEC's code"),
        ("filer_category", StringType(), "Size class at the SEC"),
        ("first_year", IntegerType(), "First calendar year with yearly figures"),
        ("last_year", IntegerType(), "Last calendar year with yearly figures"),
        (
            "filings_since",
            DateType(),
            "First day in fct_company_filing and fct_company_event. Only for companies whose filings were loaded",
        ),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("company_id", StringType(), "Which company: joins to dim_company"),
        ("calendar_year", IntegerType(), "Calendar year that the company's financial year is mostly in"),
        ("year_started_on", DateType(), "First day of the financial year"),
        ("year_ended_on", DateType(), "Last day of the financial year"),
        ("revenue", DoubleType(), "Sales of the year, USD"),
        ("operating_income", DoubleType(), "Profit of the business before interest and taxes, USD"),
        ("net_income", DoubleType(), "Profit of the year, USD. Negative: a loss"),
        ("operating_cash_flow", DoubleType(), "Cash that the business brought in, USD"),
        ("research_and_development", DoubleType(), "Spent on research and development, USD"),
        ("earnings_per_share", DoubleType(), "Diluted profit for one share, USD. As reported, not adjusted for splits"),
        ("assets", DoubleType(), "What the company owns on the last day of the year, USD"),
        ("equity", DoubleType(), "What belongs to the shareholders on the last day of the year, USD"),
        ("capital_expenditure", DoubleType(), "Spent on buildings, machines, computers and other equipment, USD"),
        ("free_cash_flow", DoubleType(), "operating_cash_flow - capital_expenditure. Below zero: it spent more, USD"),
        ("dividends_paid", DoubleType(), "Dividends paid to shareholders, USD. Empty: none, or not reported"),
        ("share_buybacks", DoubleType(), "Spent on buying back its own shares, USD. Empty: none, or not reported"),
        ("stock_compensation", DoubleType(), "Pay of employees in shares, USD"),
        ("cash", DoubleType(), "Cash and what is as good as cash on the last day of the year, USD"),
        ("long_term_debt", DoubleType(), "Loans and bonds for more than a year, on the last day of the year, USD"),
        ("net_margin", DoubleType(), "net_income / revenue"),
        ("revenue_growth", DoubleType(), "Change of the revenue to the year before, 0.1 = 10%"),
        ("filing_url", StringType(), "The filing that the figures are from"),
    ],
    key=2,
)
QUARTER_SCHEMA = _schema(
    [
        ("company_id", StringType(), "Which company: joins to dim_company"),
        ("calendar_year", IntegerType(), "Calendar year that the quarter is mostly in"),
        ("calendar_quarter", IntegerType(), "Calendar quarter, 1 to 4, that the company's quarter is mostly in"),
        ("quarter_started_on", DateType(), "First day of the company's quarter"),
        ("quarter_ended_on", DateType(), "Last day of the company's quarter"),
        ("revenue", DoubleType(), "Sales of the quarter, USD"),
        ("operating_income", DoubleType(), "Profit of the business before interest and taxes, USD"),
        ("net_income", DoubleType(), "Profit of the quarter, USD. Negative: a loss"),
        ("research_and_development", DoubleType(), "Spent on research and development, USD"),
        ("earnings_per_share", DoubleType(), "Diluted profit for one share, USD. Empty where only the year has it"),
        ("net_margin", DoubleType(), "net_income / revenue"),
        ("revenue_growth_1y", DoubleType(), "Change of the revenue to the same quarter a year before, 0.1 = 10%"),
        ("is_calculated", BooleanType(), "At least one figure is the year without its other three quarters"),
        ("filing_url", StringType(), "The filing that the figures are from"),
    ],
    key=3,
)

FILING_SCHEMA = _schema(
    [
        *_FILING_KEY,
        ("form", StringType(), "Form of the SEC, such as 10-K (year), 10-Q (quarter), 8-K (event) or 4 (insider)"),
        (
            "kind",
            StringType(),
            "Annual report, Quarterly report, Event, Holdings and trades of insiders, Planned sale by an insider, "
            "Shareholder meeting, Large shareholder, Offer of securities or Other",
        ),
        ("is_correction", BooleanType(), "Corrects an earlier filing"),
        *_FILED,
        ("description", StringType(), "Description as the company wrote it"),
        _LINK,
    ],
    key=2,
)
DIM_EVENT_SCHEMA = _schema(
    [
        ("item_code", StringType(), "Number of the event at the SEC, such as 5.02. fct_company_event joins to it"),
        ("event", StringType(), "What happened"),
        ("kind", StringType(), "Trouble, Results, Business, Money, Governance, News, Attachment or Other"),
        ("is_warning", BooleanType(), "Nearly always bad news, such as a bankruptcy or a write-off"),
    ],
    key=1,
)
EVENT_SCHEMA = _schema(
    [
        *_FILING_KEY,
        ("item_code", StringType(), "What happened: joins to dim_event"),
        *_FILED,
        ("is_correction", BooleanType(), "Corrects an earlier report"),
        _LINK,
    ],
    key=3,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def wanted_years(p: dict[str, Any], today: dt.date | None = None) -> list[int]:
    this_year = (today or dt.datetime.now(dt.UTC).date()).year
    last, n = int(p.get("end_year") or this_year), int(p["years"])
    if not 1 <= n <= MAX_YEARS:
        raise ValueError(f"years must be from 1 to {MAX_YEARS}")
    if not FIRST_YEAR <= last <= this_year:
        raise ValueError(f"end_year must be from {FIRST_YEAR} to {this_year}")
    return [y for y in range(last - n + 1, last + 1) if y >= FIRST_YEAR]


def _check(p: dict[str, Any]) -> None:
    wanted_years(p)
    if not 0 <= int(p["details"]) <= MAX_DETAILS:
        raise ValueError(f"details must be from 0 to {MAX_DETAILS}")
    source.headers(get_settings().sec_contact)


def _with_meta(ctx: StepContext, raw: pa.Table, origin: str) -> pa.Table:
    n, now = raw.num_rows, dt.datetime.now(dt.UTC)
    return (
        raw.append_column("_source", pa.array([origin] * n))
        .append_column("_batch_id", pa.array([ctx.run_id] * n))
        .append_column("_ingested_at", pa.array([now] * n, pa.timestamp("us", tz="UTC")))
    )


# ---------------------------------------------------------------------------------------------- steps
def _ingest(ctx: StepContext, table: str, wanted: list[tuple[str, str, str]], what: str) -> StepOutcome:
    s, years = get_settings(), wanted_years(ctx.params)
    span = f"{years[0]} to {years[-1]}"
    ctx.log(f"Asking the SEC for the {what} of all companies, {span}")
    parts = [
        pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in _RAW]))
        for rows in source.fetch_figures(s.sec_url, s.sec_contact, wanted)
    ]
    n = sum(p.num_rows for p in parts)
    if not ctx.quality(table, f"the source has {what} for these years", n > 0, n, "> 0"):
        raise DataQualityError(f"The SEC has no {what} from {span}")
    ensure_namespace(ctx.catalog, "brz_filings", {"comment": f"Bronze: company filings as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, table, BRONZE_SCHEMA, properties={"comment": f"As delivered: {what}. {CREDIT}"})
    data = _with_meta(ctx, pa.concat_tables(parts), SOURCE)
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [table])
    return StepOutcome(rows_in=n, rows_out=n, snapshot_id=ctx.catalog.load_table(table).current_snapshot().snapshot_id)


def ingest_figures(ctx: StepContext) -> StepOutcome:
    return _ingest(ctx, BRONZE, list(source.frames(wanted_years(ctx.params))), "figures")


def ingest_quarters(ctx: StepContext) -> StepOutcome:
    if not ctx.params["quarters"]:
        return StepOutcome(rows_in=0, rows_out=0, message="left out")
    return _ingest(ctx, BRONZE_QUARTERS, list(source.quarter_frames(wanted_years(ctx.params))), "quarterly figures")


def refine_figures(ctx: StepContext) -> StepOutcome:
    return _refine(ctx, BRONZE, SILVER, "Checked figures of each company and period")


def refine_quarters(ctx: StepContext) -> StepOutcome:
    ensure_table(ctx.catalog, BRONZE_QUARTERS, BRONZE_SCHEMA)  # without quarters there is nothing in it
    return _refine(ctx, BRONZE_QUARTERS, SILVER_QUARTERS, "Checked figures of each company and quarter")


def _refine(ctx: StepContext, bronze: str, table: str, comment: str) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_filings", {"comment": f"Silver: checked figures of companies. {CREDIT}"})
    silver = ensure_table(
        ctx.catalog,
        table,
        SILVER_SCHEMA,
        _by(4, "calendar_year"),
        properties={"comment": f"{comment}. {CREDIT}"},
    )
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Figures that were set aside"})
    wm = silver.properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(bronze)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("batch", batch)
    con.execute(f"CREATE TABLE sorted AS {FIGURES_SQL}")
    good = con.sql(
        "SELECT * EXCLUDE (reason, raw_cik, raw_value) FROM sorted WHERE reason IS NULL "
        "ORDER BY calendar_year, company_id"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT raw_cik AS cik, concept, frame, raw_value AS value, reason, accession, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL"
    ).to_arrow_table()
    total = good.num_rows + bad.num_rows
    rate = bad.num_rows / total
    if not ctx.quality(table, "less than 5% of the figures set aside", rate < 0.05, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {total} figures broke a rule, so the source may have changed")
    validate(ctx, table, SILVER_CONTRACT, good)
    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} figures aside in {REJECTS}", "WARN")
    # A run loads whole periods, so they are replaced in one commit. What a company took back is gone then, too.
    periods = sorted(set(batch["frame"].to_pylist()))
    silver.overwrite(
        conform(good, silver),
        overwrite_filter=In("frame", periods),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(table), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([bronze], [table, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        snapshot_id=ctx.catalog.load_table(table).current_snapshot().snapshot_id,
        message=f"{good.num_rows} figures, {bad.num_rows} set aside",
    )


def load_companies(ctx: StepContext) -> StepOutcome:
    """Ticker, industry and city are a request for each company, so only the largest get them, and not in every run."""
    s, n = get_settings(), int(ctx.params["details"])
    raw = ensure_table(
        ctx.catalog,
        BRONZE_COMPANIES,
        BRONZE_COMPANIES_SCHEMA,
        properties={"comment": f"Details of companies as delivered. {CREDIT}"},
    )
    companies = ensure_table(
        ctx.catalog,
        COMPANIES,
        COMPANIES_SCHEMA,
        properties={"comment": f"Name, ticker, industry and address of the largest companies. {CREDIT}"},
    )
    con = duckdb.connect()
    con.register("figures", ctx.sql(f"SELECT company_id, concept, amount FROM {_t(SILVER)}"))
    largest = [r[0] for r in con.execute(LARGEST_SQL.format(n=n)).fetchall()]
    since = (dt.datetime.now(dt.UTC) - dt.timedelta(days=DETAILS_DAYS)).isoformat()
    fresh = ctx.sql(f"SELECT DISTINCT cik FROM {_t(BRONZE_COMPANIES)} WHERE _ingested_at > TIMESTAMPTZ '{since}'")
    ask = [c for c in largest if c not in set(fresh["cik"].to_pylist())]
    ctx.log(f"Asking the SEC for the details of {len(ask)} companies ({len(largest) - len(ask)} are known)")
    rows = list(source.fetch_companies(s.sec_url, s.sec_contact, ask))
    if rows:
        raw.append(
            conform(_with_meta(ctx, pa.Table.from_pylist(rows), SOURCE_COMPANIES), raw),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
    ctx.quality(BRONZE_COMPANIES, "every company is known", len(rows) == len(ask), len(rows), len(ask), warn_only=True)
    con.register("companies_raw", ctx.sql(f"SELECT * FROM {_t(BRONZE_COMPANIES)}"))
    known = con.sql(COMPANIES_SQL).to_arrow_table()
    if known.num_rows:
        validate(ctx, COMPANIES, COMPANY_CONTRACT, known)
    companies.overwrite(conform(known, companies), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE_COMPANIES], [BRONZE_COMPANIES])
    ctx.lineage([BRONZE_COMPANIES], [COMPANIES])
    return StepOutcome(rows_in=len(rows), rows_out=known.num_rows, message=f"{len(rows)} new, {known.num_rows} known")


def ingest_filings(ctx: StepContext) -> StepOutcome:
    """The list of filings is a request for each company, so only the largest get it, but in every run."""
    if not ctx.params["filings"]:
        return StepOutcome(rows_in=0, rows_out=0, message="left out")
    s = get_settings()
    raw = ensure_table(
        ctx.catalog,
        BRONZE_FILINGS,
        BRONZE_FILINGS_SCHEMA,
        properties={"comment": f"Filings of companies as delivered. {CREDIT}"},
    )
    con = duckdb.connect()
    con.register("figures", ctx.sql(f"SELECT company_id, concept, amount FROM {_t(SILVER)}"))
    largest = [r[0] for r in con.execute(LARGEST_SQL.format(n=int(ctx.params["details"]))).fetchall()]
    ctx.log(f"Asking the SEC for the filings of {len(largest)} companies")
    schema = pa.schema([(c, pa.string()) for c in ("cik", *source.FILING)])
    parts = [
        pa.Table.from_pylist(rows, schema=schema) for rows in source.fetch_filings(s.sec_url, s.sec_contact, largest)
    ]
    ctx.quality(
        BRONZE_FILINGS,
        "every company has filings",
        len(parts) == len(largest),
        len(parts),
        len(largest),
        warn_only=True,
    )
    con.register("delivered", pa.concat_tables(parts) if parts else schema.empty_table())
    con.register("known", ctx.sql(f"SELECT cik, accession FROM {_t(BRONZE_FILINGS)}"))
    # A filing never changes: a correction is a filing of its own.
    new = con.sql(
        "SELECT * FROM delivered d WHERE NOT EXISTS (FROM known k WHERE k.cik = d.cik AND k.accession = d.accession)"
    ).to_arrow_table()
    if new.num_rows:
        raw.append(conform(_with_meta(ctx, new, SOURCE_COMPANIES), raw), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE_COMPANIES], [BRONZE_FILINGS])
    n = sum(p.num_rows for p in parts)
    return StepOutcome(rows_in=n, rows_out=new.num_rows, message=f"{new.num_rows} new of {n} filings")


def refine_filings(ctx: StepContext) -> StepOutcome:
    ensure_table(ctx.catalog, BRONZE_FILINGS, BRONZE_FILINGS_SCHEMA)  # without filings there is nothing in it
    silver = ensure_table(
        ctx.catalog,
        FILINGS,
        FILINGS_SCHEMA,
        properties={"comment": f"Checked filings of the largest companies. {CREDIT}"},
    )
    rejects = ensure_table(
        ctx.catalog, FILING_REJECTS, FILING_REJECTS_SCHEMA, properties={"comment": "Filings that were set aside"}
    )
    con = duckdb.connect()
    con.register("filings_raw", ctx.sql(f"SELECT * FROM {_t(BRONZE_FILINGS)}"))
    con.execute(f"CREATE TABLE sorted AS {FILINGS_SQL}")
    good = con.sql(
        "SELECT * EXCLUDE (reason, filing_date) FROM sorted WHERE reason IS NULL ORDER BY company_id, filed_on"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT company_id, accession, form, filing_date, reason, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NOT NULL ORDER BY 1, 2"
    ).to_arrow_table()
    total = good.num_rows + bad.num_rows
    few = bad.num_rows <= 0.05 * total
    if not ctx.quality(FILINGS, "less than 5% of the filings set aside", few, bad.num_rows, f"of {total}"):
        raise DataQualityError(f"{bad.num_rows} of {total} filings broke a rule, so the source may have changed")
    if good.num_rows:
        validate(ctx, FILINGS, FILING_CONTRACT, good)
    for table, data in ((rejects, bad), (silver, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE_FILINGS], [FILINGS, FILING_REJECTS])
    return StepOutcome(
        rows_in=total, rows_out=good.num_rows, message=f"{good.num_rows} filings, {bad.num_rows} set aside"
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(
        ctx.catalog, "gld_filings", {"comment": f"Gold: yearly and quarterly figures by company. {CREDIT}"}
    )
    dim = ensure_table(
        ctx.catalog,
        DIM_COMPANY,
        DIM_SCHEMA,
        properties={"comment": f"Companies: name, ticker, industry, city, state and region. {CREDIT}"},
    )
    fact = ensure_table(
        ctx.catalog,
        FACT,
        FACT_SCHEMA,
        _by(2, "calendar_year"),
        properties={
            "comment": f"Financial year of each company. Join dim_company on company_id. Margin and growth are "
            f"calculated. {CREDIT}"
        },
    )
    quarter = ensure_table(
        ctx.catalog,
        FACT_QUARTER,
        QUARTER_SCHEMA,
        _by(2, "calendar_year"),
        properties={
            "comment": f"Quarters of each company. Join dim_company on company_id. Few companies report their last "
            f"quarter by itself, so it is mostly the year without the other three: see is_calculated. {CREDIT}"
        },
    )
    filing, dim_event, event = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (
                FACT_FILING,
                FILING_SCHEMA,
                "What the largest companies filed with the SEC, one row for each. Join dim_company on company_id: "
                "its filings_since says how far back each company goes, so compare counts only after that day",
            ),
            (DIM_EVENT, DIM_EVENT_SCHEMA, "What can happen to a company, in plain words"),
            (
                FACT_EVENT,
                EVENT_SCHEMA,
                "What happened to the largest companies, as they told the SEC on form 8-K: one row for each event in a "
                "filing. Join dim_event on item_code and dim_company on company_id",
            ),
        )
    )
    con = duckdb.connect()
    con.register("filings", ctx.sql(f"SELECT * FROM {_t(FILINGS)}"))
    con.register(
        "known_events",
        pa.Table.from_pylist(
            [{"item_code": c, "event": e, "kind": k, "is_warning": w} for c, (e, k, w) in EVENTS.items()]
        ),
    )
    con.execute(f"CREATE TABLE events AS {EVENT_FACT_SQL}")
    con.register("figures", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("quarter_figures", ctx.sql(f"SELECT * FROM {_t(SILVER_QUARTERS)}"))
    con.register("companies", ctx.sql(f"SELECT * FROM {_t(COMPANIES)}"))
    con.register(
        "states",
        pa.Table.from_pylist([{"state_code": c, "state": s, "region": r} for c, (s, r, _) in STATES.items()]),
    )
    con.execute(f"CREATE TABLE facts AS {FACT_SQL}")
    con.execute(f"CREATE TABLE quarters AS {QUARTERS_SQL}")
    con.execute(f"CREATE TABLE dim AS {DIM_SQL}")
    facts = con.sql("SELECT * FROM facts ORDER BY calendar_year, company_id").to_arrow_table()
    n = con.execute(
        "SELECT count(DISTINCT (company_id, calendar_year)) FROM figures WHERE frame NOT LIKE '%I'"
    ).fetchall()[0][0]
    lost = con.execute("SELECT count(*) FROM facts ANTI JOIN dim USING (company_id)").fetchall()[0][0]
    lost_quarters = con.execute("SELECT count(*) FROM quarters ANTI JOIN dim USING (company_id)").fetchall()[0][0]
    lost_filings = con.execute("SELECT count(*) FROM filings ANTI JOIN dim USING (company_id)").fetchall()[0][0]
    checks = [
        ctx.quality(FACT, "one row for each company and year", facts.num_rows == n > 0, facts.num_rows, n),
        ctx.quality(FACT, "every company_id is in dim_company", lost == 0, lost, 0),
        ctx.quality(FACT_QUARTER, "every company_id is in dim_company", lost_quarters == 0, lost_quarters, 0),
        ctx.quality(FACT_FILING, "every company_id is in dim_company", lost_filings == 0, lost_filings, 0),
    ]
    if not all(checks):
        raise DataQualityError("the facts and the companies do not fit together")
    companies = con.sql("SELECT * FROM dim ORDER BY company_id").to_arrow_table()
    validate(ctx, DIM_COMPANY, COMPANY_CONTRACT, companies)
    validate(ctx, FACT, FACT_CONTRACT, facts)
    quarters = con.sql("SELECT * FROM quarters ORDER BY calendar_year, calendar_quarter, company_id").to_arrow_table()
    if quarters.num_rows:
        validate(ctx, FACT_QUARTER, QUARTER_CONTRACT, quarters)
    filings = con.sql(f"{FILING_FACT_SQL} ORDER BY company_id, filed_on, accession").to_arrow_table()
    kinds = con.sql(f"{DIM_EVENT_SQL} ORDER BY 1").to_arrow_table()
    events = con.sql("SELECT * FROM events ORDER BY company_id, filed_on, accession, item_code").to_arrow_table()
    if filings.num_rows:
        validate(ctx, FACT_FILING, FILING_CONTRACT, filings)
    if events.num_rows:
        validate(ctx, FACT_EVENT, EVENT_CONTRACT, events)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its company in between.
    dim.overwrite(conform(companies, dim), snapshot_properties={"olh.run_id": ctx.run_id})
    fact.overwrite(conform(facts, fact), snapshot_properties={"olh.run_id": ctx.run_id})
    quarter.overwrite(conform(quarters, quarter), snapshot_properties={"olh.run_id": ctx.run_id})
    for tbl, data in ((dim_event, kinds), (filing, filings), (event, events)):
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, SILVER_QUARTERS, COMPANIES, FILINGS], [DIM_COMPANY, FACT, FACT_QUARTER])
    ctx.lineage([FILINGS], [FACT_FILING, DIM_EVENT, FACT_EVENT])
    return StepOutcome(
        rows_in=n,
        rows_out=facts.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{companies.num_rows} companies, {quarters.num_rows} quarters, {events.num_rows} events",
    )


pipeline = Pipeline(
    name="filings_medallion",
    title="Company filings: Bronze → Silver → Gold",
    description="Loads the yearly and quarterly figures of all US listed companies from their filings with the SEC "
    "(revenue, profit, cash flow, assets), and what the largest of them told it, such as a new manager, a "
    "cyber attack or a bankruptcy. Builds a company dimension with state and industry, and facts of years, quarters, "
    "filings and events in Gold. The SEC wants to know who asks: set OLH_SEC_CONTACT first.",
    domain="filings",
    example="Which ten listed companies have the highest net income?",
    refresh=Refresh("0 5 * * 0", params={"end_year": None}),
    joins=(
        Join(FACT, DIM_COMPANY, "company_id"),
        Join(FACT_QUARTER, DIM_COMPANY, "company_id"),
        Join(FACT_FILING, DIM_COMPANY, "company_id"),
        Join(FACT_EVENT, DIM_COMPANY, "company_id"),
        Join(FACT_EVENT, DIM_EVENT, "item_code"),
    ),
    topics=(
        "the sec",
        "sec filing",
        "edgar",
        "10 k",
        "10 q",
        "quarterly result",
        "quarterly figure",
        "annual report",
        "company filing",
        "listed company",
        "public company",
        "us company",
        "net income",
        "free cash flow",
        "8 k",
        "form 4",
        "chief executive left",
        "new ceo",
        "bankruptcy",
        "cyber attack",
        "cybersecurity incident",
        "write off",
        "change of auditor",
    ),
    params=[
        Param("years", "integer", 3, "How many years to load, up to the last one"),
        Param("end_year", "integer", None, "Last year to load. Empty: this year"),
        Param(
            "details",
            "integer",
            300,
            "How many of the largest companies get ticker, industry, city, filings and events",
        ),
        Param("quarters", "boolean", True, "Also load the figures of each quarter"),
        Param("filings", "boolean", True, "Also load what the largest companies filed, with their events"),
    ],
    steps=[
        Step("ingest_figures", "Download the figures and append them", ingest_figures, [SOURCE], [BRONZE]),
        Step("refine_figures", "Check each figure, set bad ones aside", refine_figures, [BRONZE], [SILVER, REJECTS]),
        Step("ingest_quarters", "Download the figures of the quarters", ingest_quarters, [SOURCE], [BRONZE_QUARTERS]),
        Step(
            "refine_quarters",
            "Check each figure of a quarter, set bad ones aside",
            refine_quarters,
            [BRONZE_QUARTERS],
            [SILVER_QUARTERS, REJECTS],
        ),
        Step(
            "load_companies",
            "Download the details of the largest companies",
            load_companies,
            [SOURCE_COMPANIES, SILVER],
            [BRONZE_COMPANIES, COMPANIES],
        ),
        Step(
            "ingest_filings",
            "Download the list of filings of the largest companies and append new ones",
            ingest_filings,
            [SOURCE_COMPANIES, SILVER],
            [BRONZE_FILINGS],
        ),
        Step(
            "refine_filings",
            "Check each filing, set bad ones aside",
            refine_filings,
            [BRONZE_FILINGS],
            [FILINGS, FILING_REJECTS],
        ),
        Step(
            "build_gold",
            "Build the company dimension, and the facts of years, quarters, filings and events",
            build_gold,
            [SILVER, SILVER_QUARTERS, COMPANIES, FILINGS],
            [DIM_COMPANY, FACT, FACT_QUARTER, FACT_FILING, DIM_EVENT, FACT_EVENT],
        ),
    ],
    validate=_check,
)
