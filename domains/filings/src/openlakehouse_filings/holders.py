"""Fund holdings medallion pipeline: what each large investor reports on Form 13F to the SEC → Bronze → Silver → Gold
(ADR-0155). Whoever manages more than 100 million dollars of US shares reports them after each quarter.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_holders.reports_raw``         the reports with their covers as delivered, as text (append-only)
* ``brz_holders.holdings_raw``        the rows of their tables as delivered, as text (append-only)
* ``slv_holders.managers``            who reported each quarter, and from where
* ``slv_holders.holdings``            what each of them held, after amendments and corrections
* ``slv_holders.rejects``             rows that were set aside, with the reason
* ``gld_holders.dim_manager``         every investor, with city, state, region and country
* ``gld_holders.dim_security``        every share, fund and bond that they hold
* ``gld_holders.fct_holding``         each holding by quarter with its change; joins both dimensions
* ``gld_holders.fct_manager_quarter`` the size of each investor's portfolio by quarter
* ``gld_holders.fct_security_quarter`` how many investors hold each share, and who bought or sold
"""

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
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
from openlakehouse.pipelines.download import client
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.expressions import EqualTo
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, StringType

from . import holders_source as files
from . import source
from .edgar_places import COUNTRIES, PROVINCES
from .holders_sql import (
    DIM_MANAGER_SQL,
    DIM_SECURITY_SQL,
    FACT_SQL,
    HOLDINGS_SQL,
    MANAGER_QUARTER_SQL,
    MANAGERS_SQL,
    REPORTS_SQL,
    SECURITY_QUARTER_SQL,
)
from .pipeline import _META, Column, _by, _schema, _t, _with_meta
from .rules import HOLDING_CONTRACT, MANAGER_CONTRACT, MANAGER_QUARTER_CONTRACT, SECURITY_QUARTER_CONTRACT

CREDIT = "Source: US Securities and Exchange Commission, Form 13F. Public domain"
SOURCE = "sec:form-13f"
REPORTS = "brz_holders.reports_raw"
RAW = "brz_holders.holdings_raw"
MANAGERS = "slv_holders.managers"
HOLDINGS = "slv_holders.holdings"
REJECTS = "slv_holders.rejects"
DIM_MANAGER = "gld_holders.dim_manager"
DIM_SECURITY = "gld_holders.dim_security"
FACT = "gld_holders.fct_holding"
MANAGER_QUARTER = "gld_holders.fct_manager_quarter"
SECURITY_QUARTER = "gld_holders.fct_security_quarter"
MAX_QUARTERS = 40

_FILE: Column = ("file", StringType(), "File of the SEC, such as 01sep2026-30nov2026")
_PERIOD: Column = ("period_end", DateType(), "Last day of the quarter")
_MANAGER: Column = ("manager_id", StringType(), "Number of the investor at the SEC (CIK)")
_SECURITY: Column = ("security_id", StringType(), "Number of the security in the report (CUSIP)")
_POSITION: Column = (
    "position",
    StringType(),
    "Shares, Bond (convertible, the amount is in dollars), Put or Call (options, by the value of their shares)",
)
_TO_MANAGER: Column = ("manager_id", StringType(), "Which investor: joins to dim_manager")
_TO_SECURITY: Column = ("security_id", StringType(), "Which share, fund or bond: joins to dim_security")


def _text(columns: tuple[str, ...]) -> list[Column]:
    return [(c.lower(), StringType(), "As delivered") for c in columns]


REPORTS_SCHEMA = _schema(
    [
        _FILE,
        *_text(files.REPORT),
        *_text(tuple(c for c in files.COVER if c != "ACCESSION_NUMBER")),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
RAW_SCHEMA = _schema(
    [
        ("period", StringType(), "Last day of the quarter of the report, or empty"),
        _FILE,
        *_text(files.HOLDING),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
MANAGERS_SCHEMA = _schema(
    [
        _PERIOD,
        _MANAGER,
        ("name", StringType(), "Name on the report"),
        ("city", StringType(), "City"),
        ("place", StringType(), "State or country, as the SEC writes it"),
        ("filed_on", DateType(), "Day of the newest report that counts"),
    ],
    key=2,
)
HOLDINGS_SCHEMA = _schema(
    [
        _PERIOD,
        _MANAGER,
        _SECURITY,
        _POSITION,
        ("issuer", StringType(), "Name of the company or fund, as the investor wrote it"),
        ("class", StringType(), "Kind of share, as the investor wrote it"),
        ("figi", StringType(), "Financial Instrument Global Identifier"),
        ("shares", DoubleType(), "Shares, or dollars of a bond"),
        ("value_usd", DoubleType(), "Value at the end of the quarter, in US dollars"),
        ("is_corrected", BooleanType(), "The report was a thousand times off, which was corrected"),
        *_META,
    ],
    key=4,
)
REJECTS_SCHEMA = _schema(
    [
        *[c for c in (_PERIOD, _MANAGER, _SECURITY, _POSITION)],
        ("issuer", StringType(), "Name of the company or fund, as the investor wrote it"),
        ("shares", DoubleType(), "Shares, or dollars of a bond"),
        ("value_usd", DoubleType(), "Value as reported, in US dollars"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_MANAGER_SCHEMA = _schema(
    [
        ("manager_id", StringType(), "Number of the investor at the SEC (CIK), which the facts join to"),
        ("name", StringType(), "Name, such as BERKSHIRE HATHAWAY INC"),
        ("city", StringType(), "City of its office"),
        ("state_code", StringType(), "US state, two letters. Empty outside the United States"),
        ("state", StringType(), "Name of the US state, or of the province of Canada"),
        ("region", StringType(), "Region of the US Census Bureau: Northeast, Midwest, South or West"),
        ("country_code", StringType(), "Country, three letters (ISO), such as USA"),
        ("country", StringType(), "Name of the country"),
        ("first_period", DateType(), "First loaded quarter that it reported"),
        ("last_period", DateType(), "Last loaded quarter that it reported"),
    ],
    key=1,
)
DIM_SECURITY_SCHEMA = _schema(
    [
        ("security_id", StringType(), "Number of the security (CUSIP), which the facts join to"),
        ("issuer", StringType(), "Company or fund, in capital letters, such as NVIDIA CORPORATION"),
        ("class", StringType(), "Kind of share, in capital letters, such as COM or CL A"),
        ("figi", StringType(), "Financial Instrument Global Identifier, where a report has it"),
        ("first_period", DateType(), "First loaded quarter in which somebody held it"),
        ("last_period", DateType(), "Last loaded quarter in which somebody held it"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        _PERIOD,
        _TO_MANAGER,
        _TO_SECURITY,
        _POSITION,
        ("shares", DoubleType(), "Shares, or dollars of a bond. 0: sold in this quarter"),
        ("value_usd", DoubleType(), "Value at the end of the quarter, in US dollars. Never add quarters"),
        ("share_of_portfolio_pct", DoubleType(), "Part of what the investor reports, without options, in percent"),
        ("change_shares", DoubleType(), "Shares bought since the quarter before. Below zero: sold"),
        ("change_pct", DoubleType(), "The same in percent of the shares before. -100: all sold"),
        ("change", StringType(), "New, More, Same, Less, Sold, or Unknown without a report of the quarter before"),
    ],
    key=4,
)
MANAGER_QUARTER_SCHEMA = _schema(
    [
        _PERIOD,
        _TO_MANAGER,
        ("value_usd", DoubleType(), "Reported shares and bonds without options, in US dollars. Never add quarters"),
        ("size_rank", LongType(), "1 is the largest investor of the quarter"),
        ("positions", LongType(), "How many different shares, funds and bonds"),
        ("top10_pct", DoubleType(), "The ten largest holdings, in percent of the value"),
        ("new_positions", LongType(), "How many it did not have a quarter before"),
        ("sold_positions", LongType(), "How many it sold completely in the quarter"),
        ("change_usd", DoubleType(), "Change of the value since the quarter before, by prices and purchases"),
        ("change_pct", DoubleType(), "Change of the value since the quarter before, in percent"),
        ("options_usd", DoubleType(), "Shares that its options are for, in US dollars. Not in value_usd"),
    ],
    key=2,
)
SECURITY_QUARTER_SCHEMA = _schema(
    [
        _PERIOD,
        _TO_SECURITY,
        ("holders", LongType(), "How many large investors hold the shares"),
        ("shares_held", DoubleType(), "Shares that they hold together"),
        ("value_usd", DoubleType(), "Value of these, in US dollars. Never add quarters"),
        ("change_shares", DoubleType(), "Shares they bought since the quarter before. Below zero: sold"),
        ("buyers", LongType(), "How many of them bought in the quarter"),
        ("sellers", LongType(), "How many of them sold in the quarter, all or a part"),
        ("puts_usd", DoubleType(), "Shares that their put options are for, in US dollars. They gain when it falls"),
        ("calls_usd", DoubleType(), "Shares that their call options are for, in US dollars"),
    ],
    key=2,
)


def check(p: dict[str, Any]) -> None:
    if not 1 <= int(p["quarters"]) <= MAX_QUARTERS:
        raise ValueError(f"quarters must be from 1 to {MAX_QUARTERS}")
    this_year = dt.datetime.now(dt.UTC).year
    if p.get("end_year") is not None and not files.FIRST.year <= int(p["end_year"]) <= this_year:
        raise ValueError(f"end_year must be from {files.FIRST.year} to {this_year}")
    source.headers(get_settings().sec_contact)


def quarter_before(day: dt.date) -> dt.date:
    first = day.replace(month=day.month - 2, day=1)  # of the same quarter
    return first - dt.timedelta(days=1)


# ---------------------------------------------------------------------------------------------- steps
def _reports(path: Path) -> pa.Table:
    con = duckdb.connect()
    con.register("report", pa.concat_tables(files.read(path, "SUBMISSION", files.REPORT)))
    con.register("cover", pa.concat_tables(files.read(path, "COVERPAGE", files.COVER)))
    return con.sql("SELECT * FROM report LEFT JOIN cover USING (accession_number)").to_arrow_table()


def ingest(ctx: StepContext) -> StepOutcome:
    s, wanted, last = get_settings(), int(ctx.params["quarters"]), ctx.params.get("end_year")
    ensure_namespace(ctx.catalog, "brz_holders", {"comment": f"Bronze: reports of large investors. {CREDIT}"})
    reports = ensure_table(ctx.catalog, REPORTS, REPORTS_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    raw = ensure_table(
        ctx.catalog, RAW, RAW_SCHEMA, _by(1, "period"), properties={"comment": f"As delivered. {CREDIT}"}
    )
    known = set(ctx.sql(f"SELECT DISTINCT file FROM {_t(REPORTS)}")["file"].to_pylist())
    rows = 0
    with client(headers=source.headers(s.sec_contact)) as http, tempfile.TemporaryDirectory() as folder:
        # A file of December to February has the reports of the year before, so its last day decides.
        there = [f for f in files.listed(http, s.sec_files_url) if last is None or f.until.year <= int(last)][:wanted]
        if not ctx.quality(REPORTS, "the SEC has files for these quarters", bool(there), len(there), "> 0"):
            raise DataQualityError(f"{files.WHAT} has no file up to {last}")
        for file in there:
            if file.name in known:
                ctx.log(f"{file.name} is loaded already")
                continue
            path = Path(folder) / "file.zip"
            files.download(http, file, path)
            head = _reports(path)
            con = duckdb.connect()
            con.register("head", head)
            con.execute(
                "CREATE TABLE periods AS SELECT DISTINCT accession_number, "
                "strftime(try_strptime(upper(periodofreport), '%d-%b-%Y'), '%Y-%m-%d') AS period FROM head"
            )
            n = 0
            with raw.transaction() as tx:
                for part in files.read(path, "INFOTABLE", files.HOLDING):
                    con.register("part", part)
                    data = con.sql(
                        f"SELECT part.*, period, '{file.name}' AS file FROM part "
                        "LEFT JOIN periods USING (accession_number)"
                    ).to_arrow_table()
                    con.unregister("part")
                    tx.append(
                        conform(_with_meta(ctx, data, SOURCE), raw), snapshot_properties={"olh.run_id": ctx.run_id}
                    )
                    n += data.num_rows
            # Last: a run that breaks before this loads the file again, and only one of the two copies is used.
            head = _with_meta(ctx, head.append_column("file", pa.repeat(file.name, head.num_rows)), SOURCE)
            reports.append(conform(head, reports), snapshot_properties={"olh.run_id": ctx.run_id})
            path.unlink()
            ctx.log(f"{file.name}: {head.num_rows} reports with {n} holdings")
            rows += n
    ctx.lineage([SOURCE], [REPORTS, RAW])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{len(there)} files, {rows} new holdings")


def _periods(ctx: StepContext) -> list[tuple[dt.date, str]]:
    """The quarters that a loaded file is about, with the runs that brought something for them. A file also has a few
    late reports about earlier quarters. They count where the file of their quarter is there."""
    rows = ctx.sql(
        "WITH typed AS (SELECT file, try_strptime(upper(periodofreport), '%d-%b-%Y')::DATE AS period, _batch_id "
        f"FROM {_t(REPORTS)}), main AS (SELECT file, mode(period) AS period FROM typed GROUP BY file) "
        "SELECT period, string_agg(DISTINCT _batch_id, ',' ORDER BY _batch_id) AS runs FROM typed "
        "WHERE period IN (SELECT period FROM main) GROUP BY period ORDER BY period"
    )
    return list(zip(rows["period"].to_pylist(), rows["runs"].to_pylist(), strict=True))


def refine(ctx: StepContext) -> StepOutcome:
    """One quarter at a time: choose the reports that count, correct their unit and set bad rows aside."""
    ensure_namespace(ctx.catalog, "slv_holders", {"comment": f"Silver: checked holdings. {CREDIT}"})
    managers, holdings, rejects = (
        ensure_table(ctx.catalog, ident, schema, _by(1, "period_end"), properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (MANAGERS, MANAGERS_SCHEMA, "Who reported each quarter"),
            (HOLDINGS, HOLDINGS_SCHEMA, "What each large investor held at the end of each quarter"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    )
    total = kept = done = 0
    for period, runs in _periods(ctx):
        mark = f"olh.loaded.{period}"
        if holdings.properties.get(mark) == runs:
            continue  # nothing new about this quarter
        chosen = REPORTS_SQL.format(reports=_t(REPORTS), period=period)
        # A file that was loaded twice after a run that broke has each row twice: the newest run's rows count.
        once = (
            f"(SELECT * FROM {_t(RAW)} WHERE period = '{period}' "
            "QUALIFY row_number() OVER (PARTITION BY accession_number, infotable_sk ORDER BY _ingested_at DESC) = 1)"
        )
        rows = ctx.sql(
            f"WITH reports AS ({chosen}), found AS ({HOLDINGS_SQL.format(holdings=once, period=period)}) FROM found"
        )
        who = ctx.sql(
            "SELECT period_end, manager_id, arg_max(name, filed_on) AS name, arg_max(city, filed_on) AS city, "
            f"arg_max(place, filed_on) AS place, max(filed_on) AS filed_on FROM ({chosen}) GROUP BY ALL"
        )
        good, bad = rows.filter(pc.is_null(rows["reason"])), rows.filter(pc.is_valid(rows["reason"]))
        rate = bad.num_rows / max(rows.num_rows, 1)
        ok = good.num_rows > 0 and rate < 0.05
        if not ctx.quality(HOLDINGS, f"{period}: less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
            raise DataQualityError(f"{bad.num_rows} of {rows.num_rows} holdings of {period} broke a rule")
        corrected = pc.sum(good["is_corrected"].cast(pa.int64())).as_py()
        ctx.log(f"{period}: {who.num_rows} investors, {good.num_rows} holdings, {bad.num_rows} set aside, ")
        ctx.log(f"{period}: {corrected} holdings are from reports that were a thousand times off")
        for tbl, data in ((managers, who), (rejects, bad), (holdings, good)):
            tbl.overwrite(
                conform(data, tbl),
                overwrite_filter=EqualTo("period_end", period.isoformat()),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
        with holdings.transaction() as tx:
            tx.set_properties({mark: runs})
        total, kept, done = total + rows.num_rows, kept + good.num_rows, done + 1
    ctx.lineage([REPORTS, RAW], [MANAGERS, HOLDINGS, REJECTS])
    return StepOutcome(rows_in=total, rows_out=kept, message=f"{done} quarters, {kept} holdings")


def _places() -> dict[str, pa.Table]:
    return {
        "states": pa.Table.from_pylist([{"state_code": c, "state": s, "region": r} for c, (s, r, _) in STATES.items()]),
        "provinces": pa.Table.from_pylist([{"code": c, "province": p} for c, p in PROVINCES.items()]),
        "countries": pa.Table.from_pylist(
            [{"code": c, "country_code": iso, "country": n} for c, (iso, n) in COUNTRIES.items()]
        ),
    }


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_holders", {"comment": f"Gold: what large investors hold. {CREDIT}"})
    who = "Large investors are those with more than 100 million dollars of US shares, such as funds and banks"
    dim_manager, dim_security, fact, by_manager, by_security = (
        ensure_table(ctx.catalog, ident, schema, spec, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, spec, what in (
            (DIM_MANAGER, DIM_MANAGER_SCHEMA, None, f"Large investors with city, state and country. {who}"),
            (DIM_SECURITY, DIM_SECURITY_SCHEMA, None, "Shares, funds and bonds that large investors hold"),
            (
                FACT,
                FACT_SCHEMA,
                _by(1, "period_end"),
                "What each large investor held at the end of each quarter, and what it bought or sold. Join "
                "dim_manager on manager_id and dim_security on security_id",
            ),
            (
                MANAGER_QUARTER,
                MANAGER_QUARTER_SCHEMA,
                None,
                f"Size of each large investor's portfolio by quarter. Join dim_manager on manager_id. {who}",
            ),
            (
                SECURITY_QUARTER,
                SECURITY_QUARTER_SCHEMA,
                None,
                "How many large investors hold each share by quarter, and how many bought or sold. Join dim_security "
                "on security_id",
            ),
        )
    )
    con = duckdb.connect()
    con.register("m", ctx.sql(MANAGERS_SQL.format(managers=_t(MANAGERS))))
    for name, table in _places().items():
        con.register(name, table)
    managers = con.sql(DIM_MANAGER_SQL).to_arrow_table()
    validate(ctx, DIM_MANAGER, MANAGER_CONTRACT, managers)
    nowhere = pc.sum(pc.is_null(managers["country_code"]).cast(pa.int64())).as_py()
    ctx.quality(
        DIM_MANAGER,
        "nearly every investor has a country",
        nowhere <= 0.02 * managers.num_rows,
        nowhere,
        "2% without",
        warn_only=True,
    )
    securities = ctx.sql(DIM_SECURITY_SQL.format(holdings=_t(HOLDINGS)))
    dim_manager.overwrite(conform(managers, dim_manager), snapshot_properties={"olh.run_id": ctx.run_id})
    dim_security.overwrite(conform(securities, dim_security), snapshot_properties={"olh.run_id": ctx.run_id})
    marks = {k: v for k, v in ctx.catalog.load_table(HOLDINGS).properties.items() if k.startswith("olh.loaded.")}
    rows = 0
    for period, _ in _periods(ctx):
        earlier = quarter_before(period)
        state = f"{marks.get(f'olh.loaded.{period}')}|{marks.get(f'olh.loaded.{earlier}')}"
        if fact.properties.get(f"olh.loaded.{period}") == state:
            continue
        data = ctx.sql(FACT_SQL.format(holdings=_t(HOLDINGS), period=period, earlier=earlier))
        validate(ctx, FACT, HOLDING_CONTRACT, data)
        fact.overwrite(
            conform(data, fact),
            overwrite_filter=EqualTo("period_end", period.isoformat()),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
        with fact.transaction() as tx:
            tx.set_properties({f"olh.loaded.{period}": state})
        rows += data.num_rows
    for ident, tbl, sql, contract in (
        (MANAGER_QUARTER, by_manager, MANAGER_QUARTER_SQL, MANAGER_QUARTER_CONTRACT),
        (SECURITY_QUARTER, by_security, SECURITY_QUARTER_SQL, SECURITY_QUARTER_CONTRACT),
    ):
        data = ctx.sql(sql.format(facts=_t(FACT)))
        validate(ctx, ident, contract, data)
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([MANAGERS, HOLDINGS], [DIM_MANAGER, DIM_SECURITY, FACT])
    ctx.lineage([FACT], [MANAGER_QUARTER, SECURITY_QUARTER])
    return StepOutcome(
        rows_in=rows,
        rows_out=rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{managers.num_rows} investors, {securities.num_rows} securities, {rows} new holdings",
    )


pipeline = Pipeline(
    name="holders_medallion",
    title="Fund holdings: Bronze → Silver → Gold",
    description="Loads what each large investor holds of US shares at the end of each quarter, such as Berkshire "
    "Hathaway or BlackRock, from its reports on Form 13F to the SEC. Counts amendments, corrects reports that are a "
    "thousand times off, and builds a dimension of investors with city, state and country, one of securities, and what "
    "each of them bought and sold in Gold. The SEC wants to know who asks: set OLH_SEC_CONTACT first.",
    domain="filings",
    example="What are the ten largest holdings of Berkshire Hathaway?",
    refresh=Refresh("10 8 * * 2", params={"quarters": 2, "end_year": None}),
    joins=(
        Join(FACT, DIM_MANAGER, "manager_id"),
        Join(FACT, DIM_SECURITY, "security_id"),
        Join(MANAGER_QUARTER, DIM_MANAGER, "manager_id"),
        Join(SECURITY_QUARTER, DIM_SECURITY, "security_id"),
        Join(DIM_MANAGER, "gld_filings.dim_company", "manager_id", "company_id"),
        Join(DIM_MANAGER, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "13f",
        "fund holding",
        "institutional investor",
        "large investor",
        "hedge fund bought",
        "hedge fund hold",
        "hedge fund own",
        "berkshire",
        "blackrock",
        "vanguard",
        "who owns",
        "who holds",
        "stake in",
        "portfolio of",
    ),
    params=[
        Param("quarters", "integer", 3, "How many quarters to load, up to the last one. Each has 3 million holdings"),
        Param("end_year", "integer", None, "Last year to load, from 2013. Empty: up to the newest file"),
    ],
    steps=[
        Step("ingest", "Download the reports and append new ones", ingest, [SOURCE], [REPORTS, RAW]),
        Step(
            "refine",
            "Choose the reports that count, correct them, set bad rows aside",
            refine,
            [REPORTS, RAW],
            [MANAGERS, HOLDINGS, REJECTS],
        ),
        Step(
            "build_gold",
            "Build the investors, the securities and what was bought and sold",
            build_gold,
            [MANAGERS, HOLDINGS],
            [DIM_MANAGER, DIM_SECURITY, FACT, MANAGER_QUARTER, SECURITY_QUARTER],
        ),
    ],
    validate=check,
)
