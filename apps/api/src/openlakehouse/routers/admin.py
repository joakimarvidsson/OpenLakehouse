"""Projects, users, audit."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import versions
from ..db import AuditEvent, Project, SqlModel, User, get_db
from ..lakehouse import principals
from ..lakehouse.catalog import reset_catalog_cache
from ..lakehouse.polaris import rotate_service_credentials
from ..lakehouse.query import query_service
from ..schemas import UserOut, user_out
from ..security import ROLES, Admin, Engineer, Viewer, audit, hash_password, revoke_sessions

router = APIRouter(tags=["admin"])

TEMPLATES = [
    {"name": "blank", "title": "Blank project", "description": "An empty project."},
    {
        "name": "markets-research",
        "title": "Markets research",
        "description": "Daily exchange rates of the European Central Bank, with Gold features (markets_medallion).",
    },
    {
        "name": "weather",
        "title": "Weather",
        "description": "Real daily weather of 52 US cities from NOAA, with a location dimension (weather_medallion).",
    },
    {
        "name": "companies",
        "title": "Companies",
        "description": "Yearly figures of US listed companies from their filings with the SEC (filings_medallion).",
    },
    {
        "name": "bank-complaints",
        "title": "Complaints about banks and lenders",
        "description": "What people complain about, by company, product and state (complaints_medallion).",
    },
    {
        "name": "hedge-funds",
        "title": "Hedge funds and funding markets",
        "description": "Debt, bets and returns of hedge funds, and the markets they borrow in (funding_medallion).",
    },
    {
        "name": "economic-outlook",
        "title": "Large economies and their forecasts",
        "description": "Inflation, jobs, rates and growth now, and what the OECD expects (economies_medallion).",
    },
    {
        "name": "storms-and-earthquakes",
        "title": "Storms and earthquakes",
        "description": "Storms in the USA with their damage by county, and earthquakes worldwide (hazards_medallion).",
    },
    {
        "name": "us-counties",
        "title": "US counties",
        "description": "Where people move, what they earn and what houses cost, by county (us_counties_medallion).",
    },
    {
        "name": "emissions",
        "title": "Emissions of countries",
        "description": "Who emits how much CO2, from what and for whom, since 1750 (emissions_medallion).",
    },
    {
        "name": "currencies",
        "title": "Currencies of the world",
        "description": "Which currencies gained and lost, and which are cheap or expensive (currencies_medallion).",
    },
    {
        "name": "credit",
        "title": "What countries owe",
        "description": "Debt of households, companies and governments of 43 countries (credit_medallion).",
    },
    {
        "name": "flights",
        "title": "US flights",
        "description": "Which airlines, airports and routes are late, when and why (flights_medallion).",
    },
    {
        "name": "small-business-loans",
        "title": "US small business loans",
        "description": "Which industries, states, lenders and franchises pay their loans back (loans_medallion).",
    },
    {
        "name": "medicare",
        "title": "Medicare and Medicaid",
        "description": "What the US spends on each drug, and on care in each state and county (medicare_medallion).",
    },
    {
        "name": "elections",
        "title": "US election campaigns",
        "description": "Who raises and spends the money in campaigns for Congress and President (elections_medallion).",
    },
    {
        "name": "road-safety",
        "title": "Road deaths and recalls",
        "description": "Who dies on US roads, when and why, and which vehicles are recalled (roads_medallion).",
    },
    {
        "name": "air-quality",
        "title": "Air quality in the USA",
        "description": "Where and when the air is bad, what is in it, and how it changed since 1980 (air_medallion).",
    },
    {
        "name": "moves-and-incomes",
        "title": "Moves and incomes in the USA",
        "description": "Which places win and lose people, who they are, and what they earn (moves_medallion).",
    },
    {
        "name": "colleges",
        "title": "Colleges in the USA",
        "description": "What colleges cost, who finishes, and which degrees pay (colleges_medallion).",
    },
    {
        "name": "us-health",
        "title": "Health in the USA",
        "description": "Drug overdoses by month, causes of death, and the health of every county (health_medallion).",
    },
    {
        "name": "us-regulations",
        "title": "Rules of the US government",
        "description": "New rules and what is planned, by agency, and executive orders by president "
        "(regulations_medallion).",
    },
    {
        "name": "ai-models",
        "title": "AI models and data centers",
        "description": "How able open and closed AI models are, what they need, and the data centers behind them "
        "(ai_models_medallion).",
    },
    {
        "name": "fund-holdings",
        "title": "Fund holdings",
        "description": "Which US shares large investors hold, and what they buy and sell (holders_medallion).",
    },
    {
        "name": "insider-trades",
        "title": "Insider trades",
        "description": "What directors, officers and large owners buy and sell of their own company "
        "(insiders_medallion).",
    },
    {
        "name": "private-offerings",
        "title": "Private offerings",
        "description": "Startups, funds and other companies that raise money without a public offering "
        "(offerings_medallion).",
    },
    {
        "name": "stock-trading",
        "title": "Stock trading",
        "description": "How US stocks and funds are traded: volumes, cancelled and hidden orders (trading_medallion).",
    },
    {
        "name": "county-profiles",
        "title": "US county profiles",
        "description": "Everything about each county together, and counties like it (county_profiles).",
    },
    {
        "name": "climate",
        "title": "US climate since 1895",
        "description": "Temperature, rain and drought by county, and where it gets warmer (climate_medallion).",
    },
    {
        "name": "us-jobs",
        "title": "US businesses and jobs",
        "description": "Jobs, wages and industries by county, and what each is known for (businesses_medallion).",
    },
    {
        "name": "us-homes",
        "title": "New homes in the USA",
        "description": "Building permits of houses and apartments by county, state and year (homes_medallion).",
    },
    {
        "name": "us-nonprofits",
        "title": "US nonprofits",
        "description": "Charities, foundations and unions with revenue and assets (nonprofits_medallion).",
    },
    {
        "name": "football",
        "title": "International football",
        "description": "Strength of national teams, who would win today, and past forecasts (football_medallion).",
    },
    {
        "name": "conflicts",
        "title": "War and organized violence",
        "description": "People killed in conflicts since 1989 by country, parties and place (conflicts_medallion).",
    },
    {
        "name": "refugees",
        "title": "Refugees and asylum",
        "description": "Who fled from where to where since 1951, and requests for asylum (refugees_medallion).",
    },
    {
        "name": "medicine-prices",
        "title": "Prices of medicines in US pharmacies",
        "description": "What each medicine costs, how that changed, and brands against generics (medicines_medallion).",
    },
    {
        "name": "how-americans-live",
        "title": "How Americans live",
        "description": "Rent, incomes, poverty, jobs and commutes by state, city and county (households_medallion).",
    },
    {
        "name": "security-flaws",
        "title": "Security flaws and attacks",
        "description": "Known security flaws by month, maker and kind, and which are used in attacks "
        "(vulnerabilities_medallion).",
    },
    {
        "name": "market-stress",
        "title": "Stress in financial markets",
        "description": "How stressed the markets of the world are since 2000, why, and the worst days "
        "(market_stress_medallion).",
    },
    {
        "name": "exoplanets",
        "title": "Planets around other stars",
        "description": "Every confirmed planet around another star: when and how they were found, their sizes, and "
        "the nearest that get about as much light as Earth (exoplanets_medallion).",
    },
    {
        "name": "mortgages",
        "title": "US mortgages",
        "description": "Home loans by year, purpose and state, how often lenders say no, and the largest lenders "
        "(mortgages_medallion).",
    },
    {
        "name": "occupations",
        "title": "Occupations and AI",
        "description": "In which occupations people use AI, what robots can do, and the skills, tasks and software of "
        "one occupation (occupations_medallion).",
    },
    {
        "name": "government-cash",
        "title": "Daily money of the US government",
        "description": "What the US government takes in and pays out until yesterday: tariffs and refunds, Social "
        "Security, interest and defense (government_cash_medallion).",
    },
    {
        "name": "foods",
        "title": "What is in food",
        "description": "Which foods have the most of a nutrient, what one food has of all of them, protein and sugar "
        "by group (foods_medallion).",
    },
    {
        "name": "hurricanes",
        "title": "Hurricanes",
        "description": "The newest season against the normal, hurricanes since 1851, where they came ashore, and the "
        "track of a storm on the map (hurricanes_medallion).",
    },
    {
        "name": "borders",
        "title": "Who enters the USA by land",
        "description": "People, cars and trucks from Mexico and Canada since 1996, and the busiest border crossings on "
        "the map (borders_medallion).",
    },
    {
        "name": "wealth",
        "title": "Who owns the wealth of the USA",
        "description": "Shares of the top 1%, the bottom half, generations, ages and others in wealth, stocks and "
        "debts since 1989 (wealth_medallion).",
    },
    {
        "name": "space",
        "title": "Rockets, satellites and space debris",
        "description": "Rocket launches into orbit since 1957, launch sites, working satellites and debris "
        "(space_medallion).",
    },
    {
        "name": "population",
        "title": "Population of the world to 2100",
        "description": "People of the world and of every country since 1950 and to 2100, births, deaths and ages "
        "(population_medallion).",
    },
    {
        "name": "planet",
        "title": "How the planet changes",
        "description": "Temperature since 1850, CO2 and methane in the air, sea ice and sea level (planet_medallion).",
    },
    {
        "name": "state-profiles",
        "title": "US state profiles",
        "description": "Everything about each US state together, and states like it (state_profiles).",
    },
    {
        "name": "country-profiles",
        "title": "Country profiles",
        "description": "Everything about each country of the world together, and countries like it (country_profiles).",
    },
    {
        "name": "company-profiles",
        "title": "US company profiles",
        "description": "Everything about each US listed company together, and companies like it (company_profiles).",
    },
    {
        "name": "countries",
        "title": "Countries of the world",
        "description": "Population, economy, health and energy of every country since 1960 (countries_medallion).",
    },
    {
        "name": "interest-rates",
        "title": "Interest rates",
        "description": "What US government bonds pay, the yield curve and expected inflation (yields_medallion).",
    },
    {
        "name": "national-debt",
        "title": "US national debt",
        "description": "What the US government owes by day and by kind of security, and its interest (debt_medallion).",
    },
    {
        "name": "government-budget",
        "title": "US government budget",
        "description": "Taxes, customs duties, spending and the deficit of the US government by month "
        "(budget_medallion).",
    },
    {
        "name": "european-economies",
        "title": "European economies",
        "description": "Inflation, unemployment, bond yields and industry of European countries by month "
        "(europe_medallion).",
    },
    {
        "name": "electricity",
        "title": "Electricity of the world",
        "description": "What every country makes its electricity from, and how clean it is (electricity_medallion).",
    },
    {
        "name": "centralbanks",
        "title": "Central banks",
        "description": "Policy rates of central banks, every raise and cut, and inflation (central_banks_medallion).",
    },
    {
        "name": "us-banks",
        "title": "Banks of the United States",
        "description": "Deposits, hidden losses and failures of American banks (us_banks_medallion).",
    },
    {
        "name": "house-prices",
        "title": "US house prices",
        "description": "House prices of every American state and 410 cities (house_prices_medallion).",
    },
    {
        "name": "foreign-holders",
        "title": "Foreign holders of US securities",
        "description": "Who abroad holds American debt, stocks and bonds, by month (foreign_holdings_medallion).",
    },
    {
        "name": "government-contracts",
        "title": "US government contracts",
        "description": "What the US government buys, from which companies, in which states (contracts_medallion).",
    },
    {
        "name": "government-grants",
        "title": "US government grants",
        "description": "Which states and programmes get federal money, with and without Medicaid (grants_medallion).",
    },
    {
        "name": "farm-goods",
        "title": "Farm goods",
        "description": "Harvests, trade and stocks by country from the US Department of Agriculture "
        "(agriculture_medallion).",
    },
    {
        "name": "commodity-prices",
        "title": "Commodity prices",
        "description": "Monthly prices of raw materials since 1960 from the World Bank (commodities_medallion).",
    },
    {
        "name": "futures-positions",
        "title": "Futures positions",
        "description": "Who holds US futures, from the weekly report of the CFTC (positions_medallion).",
    },
    {
        "name": "crypto-research",
        "title": "Crypto research",
        "description": "Daily prices and funding rates of futures on Hyperliquid, read only (crypto_medallion).",
    },
]
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,127}$")


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    template: str | None = None


def _project(p: Project) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "template": p.template,
        "created_by": p.created_by,
        "created_at": p.created_at,
    }


@router.get("/projects/templates")
def templates(p: Viewer) -> list[dict[str, str]]:
    return TEMPLATES


@router.get("/projects")
def list_projects(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    return [_project(x) for x in db.scalars(select(Project).order_by(Project.name))]


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    if not NAME.match(body.name):
        raise HTTPException(422, "Invalid project name")
    if body.template and body.template not in {t["name"] for t in TEMPLATES}:
        raise HTTPException(422, f"Unknown template {body.template}")
    proj = Project(name=body.name, description=body.description, template=body.template, created_by=p.username)
    db.add(proj)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, f"Project {body.name} already exists") from None
    audit("project.create", "allowed", p.username, body.name)
    return _project(proj)


@router.get("/projects/{project_id}")
def get_project(project_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    proj = db.get(Project, project_id)
    if proj is None:
        raise HTTPException(404, "Project not found")
    return _project(proj)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, p: Admin, db: Annotated[Session, Depends(get_db)]) -> Response:
    proj = db.get(Project, project_id)
    if proj is None:
        raise HTTPException(404, "Project not found")
    # Model definitions go with the project; their Iceberg tables stay in the lakehouse (ADR-0026).
    db.execute(sa_delete(SqlModel).where(SqlModel.project_id == proj.id))
    versions.forget_project(db, proj.id)
    db.delete(proj)
    db.commit()
    audit("project.delete", "allowed", p.username, proj.name)
    return Response(status_code=204)


class UserIn(BaseModel):
    username: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,63}$")
    password: str = Field(min_length=12, max_length=256)
    role: str
    display_name: str = ""


class UserPatch(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = Field(None, min_length=12, max_length=256)


@router.get("/users", response_model=list[UserOut])
def list_users(p: Admin, db: Annotated[Session, Depends(get_db)]) -> list[UserOut]:
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserIn, p: Admin, db: Annotated[Session, Depends(get_db)]) -> UserOut:
    if body.role not in ROLES:
        raise HTTPException(422, f"role must be one of {ROLES}")
    u = User(
        username=body.username,
        display_name=body.display_name,
        role=body.role,
        password_hash=hash_password(body.password),
    )
    db.add(u)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "Username already exists") from None
    audit("user.create", "allowed", p.username, body.username, f"role={body.role}")
    return user_out(u)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: str, body: UserPatch, p: Admin, db: Annotated[Session, Depends(get_db)]) -> UserOut:
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "User not found")
    if (u.auth_source or "local") != "local" and (body.password or (body.role is not None and body.role != u.role)):
        # SSO users (ADR-0032): the identity provider owns the password and the role; only disabling is local.
        raise HTTPException(
            422, "This is a single sign-on account: change its role or password in the identity provider"
        )
    if body.role is not None:
        if body.role not in ROLES:
            raise HTTPException(422, f"role must be one of {ROLES}")
        if u.id == p.id and body.role != "admin":
            raise HTTPException(409, "You cannot remove your own admin role")
        u.role = body.role
    if body.disabled is not None:
        if u.id == p.id and body.disabled:
            raise HTTPException(409, "You cannot disable yourself")
        u.disabled = body.disabled
    if body.password:
        u.password_hash = hash_password(body.password)
    if body.disabled or (body.password and u.id != p.id):
        # Single logout (ADR-0039): a disabled account or one whose password an admin reset loses its sessions.
        revoke_sessions(u)
    db.commit()
    if body.role is not None or body.disabled:
        # Per-user catalog principal (ADR-0035): revoke what the new role does not allow, delete when disabled.
        principals.access_changed(u.id, u.username, None if u.disabled else u.role)
    audit(
        "user.update",
        "allowed",
        p.username,
        u.username,
        f"role={body.role} disabled={body.disabled} password={'changed' if body.password else 'unchanged'}",
    )
    return user_out(u)


@router.get("/audit")
def audit_log(
    p: Admin, db: Annotated[Session, Depends(get_db)], limit: int = Query(100, ge=1, le=1000)
) -> list[dict[str, Any]]:
    rows = db.scalars(select(AuditEvent).order_by(desc(AuditEvent.id)).limit(limit))
    return [
        {
            "id": r.id,
            "at": r.at,
            "username": r.username,
            "action": r.action,
            "resource": r.resource,
            "outcome": r.outcome,
            "detail": r.detail,
        }
        for r in rows
    ]


@router.post("/admin/rotate-catalog-credentials")
def rotate(p: Admin) -> dict[str, Any]:
    """Rotate the Polaris service principals' secrets (see docs/operations/credential-rotation.md)."""
    rotated = rotate_service_credentials()
    reset_catalog_cache()
    query_service().reset()
    audit("catalog.credentials.rotate", "allowed", p.username, ",".join(rotated))
    return {"rotated": rotated}
