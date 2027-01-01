"""Whether a query answers what was asked (ADR-0151): the last year and not all of them, and those who sold the most and
not those who bought the most. Small models get both wrong, and the result looks right. Only what the question says
in so many words is checked, and the answer is a note for the model: the query may be right after all. Figures that
cover a whole year in each row, and are added up over the months, or are set against a single month, are found
without the question (ADR-0157), and so are distances reckoned from degrees (ADR-0185), figures of a period that is
not published in whole (ADR-0167), a last year that is counted from today where the data ends earlier (ADR-0205),
rows that are counted where a figure was to be added up (ADR-0208), rows that do not say what they are about
(ADR-0190), kinds of rows that must stay apart, and a ranking of a few names
that the model chose itself (ADR-0199). A ranking by a change in percent, where the question asks who has the most,
is found too (ADR-0216)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import sqlglot
from sqlglot import exp

Column = dict[str, Any]  # name, type and doc
Describe = Callable[[str, str], list[Column]]
# What would make the query right: a condition to add, or one to take out.
Edits = list[str | exp.In]

_NUMBERS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]
PERIOD = re.compile(
    rf"\b(?:last|past)\s+(?:(\d{{1,3}}|{'|'.join(_NUMBERS)})\s+)?(year|quarter|month|week|day)s?\b", re.I
)
# These names say that a period is in the figure itself, such as change_1y_pct.
_WITH_PERIOD = re.compile(r"(^|_)(\d+[dwmy]|ytd|to_date|year|month|week|day|date|quarter)(_|$)", re.I)
LESS = re.compile(
    r"\b(sold|sells?|selling|sellers?|lost|loses?|losing|fell|falls?|fallen|dropped|shrank|declined)\b", re.I
)
MOST = re.compile(r"\b(most|biggest|largest|strongest|top)\b", re.I)
# Each row has the figure of a whole year, or of the year so far, such as interest_12m_usd or change_1y_pct.
_ROLLING = re.compile(r"(^|_)(\d+[wmy]|so_far|to_date|ytd)(_|$)", re.I)
_LAST = re.compile(r"(^|_)last_(\d+[wmy])(_|$)", re.I)
_NEVER_ADD = re.compile(r"\bnever add\b", re.I)
# What there is at one moment. The next year or quarter counts the same people and the same money again (ADR-0221).
_STOCK = re.compile(
    r"(^|_)(population|residents|employees|headcount|students|assets|deposits|endowment|capacity)(_(usd|eur|gw|mw))?$",
    re.I,
)
# Tables such as fct_county_year. Others have each thing once, some with the date of its last report.
_BY_PERIOD = re.compile(r"_(year|quarter|month|week|day)$", re.I)
# Said in the description of a column whose kinds of rows must not be added up, or not be ranked together.
_NEVER_TOGETHER = re.compile(r"\b(never (add|mix|compare)|do not mix|choose one|take one of|one of them)\b", re.I)
_RANK_ONE = re.compile(r"\b(before you rank|when you rank)\b", re.I)
RANKING = re.compile(
    r"\b(which|what|who|most|least|highest|lowest|biggest|largest|smallest|strongest|best|worst|top|first)\b", re.I
)
_RANGE = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
# Tables with this column say of each period whether all of it is published.
COMPLETE = "is_complete"
# A change set against what was there before, such as homes_change_pct: a place that went from 1 to 9 is first in it.
_RELATIVE = re.compile(r"(^|_)(change|growth)(_\w+)?_(pct|percent)$|(^|_)growth(_rate)?$", re.I)
_ASKS_CHANGE = re.compile(
    r"\b(chang\w+|gr[eo]w\w*|growth|increas\w+|ris(e|es|en|ing)|rose|gain\w*|fast\w*|slow\w*|jump\w*|surg\w+|climb\w*|"
    r"compar\w+|improv\w+|wors\w+|better|up|down|percent\w*|rates?|than|trend\w*|decreas\w+|declin\w+|drop\w*|perform\w*|returns?|"
    r"shr[aiu]nk\w*|fall\w*|boom\w*|recover\w*|inflation|dearer|cheaper)\b|%",
    re.I,
)
_PERIOD_KEY = re.compile(r"^(fiscal_year|year)$", re.I)
BELOW_ZERO = re.compile(r"\b(below zero|negative)\b", re.I)


def _is_number(c: Column) -> bool:
    return str(c.get("type", "")).lower().startswith(("int", "long", "bigint", "float", "double", "decimal"))


def _is_date(c: Column) -> bool:
    return str(c.get("type", "")).lower().startswith(("date", "timestamp"))


def _period(question: str, tree: exp.Expression, tables: dict[str, list[Column]], edits: Edits) -> str:
    m = PERIOD.search(question)
    if not m:
        return ""
    if any(_WITH_PERIOD.search(c.name) for c in tree.find_all(exp.Column)):
        return ""
    count = _length(m)
    for name, columns in sorted(tables.items(), key=lambda t: ".fct_" not in t[0]):  # a dimension has other dates
        if dates := [c["name"] for c in columns if _is_date(c)]:
            unit = m[2].upper()
            condition = f"{dates[0]} > (SELECT max({dates[0]}) FROM {name}) - INTERVAL {count} {unit}"
            edits.append(condition)
            return (
                f"the user asked about the last {f'{count} ' if m[1] else ''}{m[2].lower()}{'s' if count > 1 else ''}, "
                f"and this query counts all the time that {name} has. Add: {condition}"
            )
    return ""


def _length(m: re.Match[str]) -> int:
    """How many of its units the period of a question has: "last two years" has 2."""
    n = (m[1] or "1").lower()
    return int(n) if n.isdigit() else _NUMBERS.index(n) + 1


def _highest_first(tree: exp.Expression) -> exp.Expression | None:
    """What the query puts the highest of first, with the name or number of a column of the result looked up."""
    order = tree.args.get("order")
    if not (order and isinstance(tree, exp.Select) and order.expressions[0].args.get("desc")):
        return None
    by: exp.Expression = order.expressions[0].this
    if isinstance(by, exp.Literal) and by.is_int and int(by.this) <= len(tree.expressions):
        return tree.expressions[int(by.this) - 1]
    if isinstance(by, exp.Column) and not by.table:
        return next((e for e in tree.expressions if e.alias_or_name.lower() == by.name.lower()), by)
    return by


def _by_change(question: str, tree: exp.Expression, tables: dict[str, list[Column]]) -> str:
    """Who has the most, ranked by the change in percent. A small model was asked where most new homes were allowed, and
    named counties that went from one home to nine."""
    # "Who built the most, and how did that change?" asks for the most in its first part.
    parts = [x for x in re.split(r"[,;:.?!]|\band\b", question) if MOST.search(x)]
    if not parts or any(_ASKS_CHANGE.search(x) for x in parts) or LESS.search(question):
        return ""
    by = _highest_first(tree)
    known = {c["name"].lower() for columns in tables.values() for c in columns}
    for c in by.find_all(exp.Column) if by is not None else ():
        name = c.name.lower()
        if name in known and (m := _RELATIVE.search(name)):
            figure = name[: m.start()]
            better = "Order by the figure itself"
            if figure in known:
                new = tree.copy()
                new.args["order"].expressions[0].set("this", exp.column(figure, table=c.args.get("table")))
                better = f"Order by {figure}: {new.sql(dialect='duckdb')}"
            return (
                f"the question asks for the most, and this query puts the highest {c.name} first, which is a change "
                f"and is highest where there was very little before. {better}"
            )
    return ""


def _direction(question: str, tree: exp.Expression, tables: dict[str, list[Column]]) -> str:
    less = LESS.search(question)
    if not (less and MOST.search(question)):
        return ""
    by = _highest_first(tree)
    if by is None or by.find(exp.Abs, exp.Neg):
        return ""
    signed = {c["name"].lower() for cs in tables.values() for c in cs if BELOW_ZERO.search(str(c.get("doc") or ""))}
    for c in by.find_all(exp.Column):
        if c.name.lower() in signed:
            return (
                f"{c.name} is below zero where something was sold or fell, and this query puts the highest first. "
                f"For who {less[0].lower()} the most, put the lowest first: ORDER BY ... ASC"
            )
    return ""


def _one_period(c: exp.Column) -> bool:
    """Whether the query names, shows or groups by this period, and does not only say from when on."""
    if c.find_ancestor(exp.Order, exp.Max, exp.Min):
        return False
    limit = c.find_ancestor(*_RANGE)
    # From the newest one on is one period, too.
    return limit is None or bool(limit.find(exp.Subquery) and not limit.find(exp.Interval))


def _left_out(tree: exp.Expression, rolling: set[str]) -> str:
    """The query without the sums of these columns, when it adds up other figures too. Asked how much was paid back in
    tariffs, a small model added up the payments of each day, which is right, and beside them the totals of the twelve
    months until each day: nine trillion dollars."""
    if not isinstance(tree, exp.Select) or tree.args.get("having") or tree.args.get("qualify"):
        return ""
    kept, gone = [], []
    for e in tree.expressions:
        (
            gone
            if any(c.name.lower() in rolling for total in e.find_all(exp.Sum) for c in total.find_all(exp.Column))
            else kept
        ).append(e)
    names = {e.alias.lower() for e in gone if e.alias}
    order, group = tree.args.get("order"), tree.args.get("group")
    if order and any(c.name.lower() in rolling | names for c in order.find_all(exp.Column)):
        return ""
    if any(clause and list(clause.find_all(exp.Literal)) for clause in (order, group)):  # by place, which changes
        return ""
    if not any(e.find(exp.Sum) for e in kept):
        return ""
    new = tree.copy()
    new.set("expressions", [e.copy() for e in kept])
    return new.sql(dialect="duckdb")


def _added_up(tree: exp.Expression, tables: dict[str, list[Column]], edits: Edits) -> str:
    for total in tree.find_all(exp.Sum):
        added = {c.name.lower() for c in total.find_all(exp.Column)}
        # Deaths of all years for each person in all years is a fair rate.
        ratio = total.find_ancestor(exp.Div)
        stock = {n for n in added if _STOCK.search(n) and not (ratio and len(list(ratio.find_all(exp.Sum))) > 1)}
        for name, columns in tables.items():
            rolling = [
                c["name"]
                for c in columns
                if c["name"].lower() in added
                and (
                    (c["name"].lower() in stock and _BY_PERIOD.search(name))
                    or _ROLLING.search(c["name"])
                    or _NEVER_ADD.search(str(c.get("doc") or ""))
                )
            ]
            periods = [
                c["name"]
                for c in columns
                if _is_date(c) and _WITH_PERIOD.search(c["name"]) and not c["name"].lower().startswith("as_of")
            ]
            if not periods and any(
                c["name"].lower() in stock or _NEVER_ADD.search(str(c.get("doc") or ""))
                for c in columns
                if c["name"] in rolling
            ):
                # A table of years, such as the refugees in a country: the same people are counted again each year.
                periods = [c["name"] for c in columns if _PERIOD_KEY.search(c["name"])]
            if not (rolling and periods):
                continue
            used = [c for c in tree.find_all(exp.Column) if c.name.lower() in {p.lower() for p in periods}]
            if any(_one_period(c) for c in used):
                continue
            if rest := _left_out(tree, {r.lower() for r in rolling}):
                return (
                    f"{rolling[0]} is a total of a longer time in each row already, and must not be added up. "
                    f"Leave it out; {WHOLE}{rest}"
                )
            condition = f"{periods[0]} = (SELECT max({periods[0]}) FROM {name})"
            edits.append(condition)
            return (
                f"{rolling[0]} must not be added up over time, and this query adds the rows of every {periods[0]}. "
                f"Take the newest one: {condition}"
            )
    return ""


def _single(side: Any) -> set[str]:
    """The columns of one side of a minus that are not added up in it."""
    found = side.find_all(exp.Column) if isinstance(side, exp.Expression) else ()
    return {c.name.lower() for c in found if not c.find_ancestor(exp.Sum)}


def _set_against(tree: exp.Expression, tables: dict[str, list[Column]]) -> str:
    """Twelve months minus one month. A small model took the column of the month for the year before."""
    for minus in tree.find_all(exp.Sub):
        left, right = _single(minus.this), _single(minus.expression)
        for columns in tables.values():
            names = {c["name"].lower() for c in columns}
            for long in sorted((left ^ right) & names):
                other = right if long in left else left
                unit = long.rsplit("_", 1)[-1]
                m = _LAST.search(long)
                short = [c for c in sorted(other & names) if c.endswith(f"_{unit}") and not _WITH_PERIOD.search(c)]
                if not (m and short):
                    continue
                text = f"each row of {long} covers {m[2]} and each row of {short[0]} one period: they do not compare"
                ready = f"change_1y_{unit}"
                if ready in names:
                    return f"{text}. {ready} is the change of {long} since a year before: use that"
                return f"{text}. Compare {long} with {long} of an earlier row"
    return ""


def _by_degrees(tree: exp.Expression) -> str:
    """A distance from the differences of coordinates, as if the earth were flat and a degree the same everywhere."""
    if any(f.name.lower() == "distance_km" for f in tree.find_all(exp.Anonymous)) or tree.find(exp.Cos):
        return ""
    for minus in tree.find_all(exp.Sub):
        sides = minus.this, minus.expression
        if all(isinstance(s, exp.Column) and "longitude" in s.name.lower() for s in sides):
            theirs, ours = (s.table and f"{s.table}." for s in sides)
            return (
                "a degree of longitude is shorter the farther a place is from the equator, so this distance is wrong. "
                f"Use the function distance_km({ours}latitude, {ours}longitude, {theirs}latitude, {theirs}longitude), "
                "which gives kilometers"
            )
    return ""


def _names(texts: list[str], question: str) -> list[str]:
    """Those of the texts that the question has, as they are or in the singular or plural."""
    said = f" {' '.join(re.findall(r'[a-z0-9]+', question.lower()))} "

    def forms(text: str) -> set[str]:
        words = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
        one = re.sub(r"(?<=[a-z]{2})ies$", "y", words) if words.endswith("ies") else words.removesuffix("s")
        return {f for f in (words, one, f"{one}s", re.sub(r"y$", "ies", one)) if f}

    return [t for t in texts if any(f" {f} " in said for f in forms(t))]


def _adds(select: exp.Select) -> bool:
    """Whether it adds up, counts or averages rows, in itself and not in a query within it. The newest day is a max."""
    found = (f for part in select.expressions for f in part.find_all(exp.Sum, exp.Avg, exp.Count, exp.Median))
    return any(f.find_ancestor(exp.Select) is select for f in found)


def _kept_apart(question: str, tree: exp.Expression, tables: dict[str, list[Column]], edits: Edits) -> str:
    """The rows of a table are of kinds that must not be added up or ranked together, and the query does not name the
    column that says which kind a row is. The description of the column says so."""
    named = {c.name.lower() for c in tree.find_all(exp.Column)}
    chosen = any(isinstance(f.this, exp.Column) and _is_text(f) for f in tree.find_all(exp.EQ, exp.In, exp.Like))
    for select in tree.find_all(exp.Select):
        adds, ranks = _adds(select), bool(select.args.get("order")) and not chosen
        own = [t for t in select.find_all(exp.Table) if t.find_ancestor(exp.Select) is select] if adds or ranks else []
        for name, c in [(n, c) for n in (f"lakehouse.{t.db}.{t.name}" for t in own) for c in tables.get(n, [])]:
            doc, kind = str(c.get("doc") or ""), str(c.get("type", "")).lower()
            if c["name"].lower() in named or not (kind in ("string", "varchar") or "choose one" in doc.lower()):
                continue
            if not (adds and _NEVER_TOGETHER.search(doc) or ranks and _RANK_ONE.search(doc)):
                continue
            kinds = [k.strip() for k in re.split(r",| or | and ", re.split(r"[.:;(]", doc)[0]) if k.strip()]
            asked = _names(kinds, question)
            condition = f"{c['name']} = '{asked[0]}'" if len(asked) == 1 else ""
            if condition:
                edits.append(condition)
            how = (
                f"The question is about {asked[0]}. Add: {condition}"
                if len(asked) == 1
                else f"Add a condition on {c['name']}, or group by it"
            )
            return f"{name} has a column {c['name']} ({doc.rstrip('.')}), and this query mixes its rows. {how}"
    return ""


def _is_text(f: exp.Expression) -> bool:
    texts = f.expressions if isinstance(f, exp.In) else [f.expression]
    return bool(texts) and all(isinstance(x, exp.Literal) and x.is_string for x in texts)


def _own_choice(question: str, tree: exp.Expression, edits: Edits) -> str:
    """A ranking of the states, companies or countries that the model thought of, and not of all."""
    order = tree.args.get("order")
    if not (RANKING.search(question) and order and (tree.args.get("limit") or order.expressions[0].args.get("desc"))):
        return ""  # Rows in the order of time are no ranking.
    for f in tree.find_all(exp.In):
        if len(f.expressions) < 3 or not isinstance(f.this, exp.Column) or not _is_text(f) or f.find_ancestor(exp.Not):
            continue
        parts = [x for x in (*tree.expressions, tree.args.get("group")) if x]
        shown = {c.name.lower() for part in parts for c in part.find_all(exp.Column)}
        texts = [x.this for x in f.expressions]
        if f.this.name.lower() in shown and not _names(texts, question):
            edits.append(f)
            return (
                f"the question does not name {', '.join(texts[:3])} and others in {f.this.name} IN (...), so one "
                "that you left out can be higher. Take this condition out, unless the question is about these only: "
                "the order and the limit find the right ones"
            )
    return ""


def _corrected(tree: exp.Expression, edits: Edits) -> str:
    """The whole query with these changes. A small model was told three times to add a period, and sent the same query
    each time. Only for a query of one table, where it is clear where a condition belongs."""
    if not isinstance(tree, exp.Select) or len(list(tree.find_all(exp.Table))) != 1:
        return ""
    new = tree.copy()
    for out in (e for e in edits if isinstance(e, exp.In)):
        f = next(x for x in new.find_all(exp.In) if x == out)
        above = f.parent
        if isinstance(above, exp.Where):
            new.set("where", None)
        elif isinstance(above, exp.And):
            above.replace(above.expression if above.this is f else above.this)
        else:
            return ""
    for condition in (e for e in edits if isinstance(e, str)):
        new = new.where(sqlglot.parse_one(condition, read="duckdb"), copy=False)
    return new.sql(dialect="duckdb")


WHOLE = "with that, the whole query is: "
_BETTER = re.compile(r": ((?:SELECT|WITH)\b.*)$", re.I | re.S)


def better(why: str) -> str:
    """The corrected query in what ``missed`` said, or nothing."""
    m = _BETTER.search(why)
    return m[1].strip() if m else ""


def reason(why: str) -> str:
    """What is wrong, for people: without what the model should do about it."""
    return re.split(r"\. |; |: ", why, maxsplit=1)[0].rstrip(".")


def _number_as_name(tree: exp.Expression, tables: dict[str, list[Column]]) -> tuple[str, exp.Expression] | None:
    """The query groups by a number and calls it a country. A small model took ``hosted``, the people whom a country
    hosts, for the country that hosts them. Returns what is wrong, and the query with the right column."""
    if not isinstance(tree, exp.Select) or not tree.args.get("group") or len(tables) != 1:
        return None
    ((_, columns),) = tables.items()
    numbers = {c["name"].lower() for c in columns if _is_number(c) and not _PERIOD_KEY.search(c["name"])}
    texts = {c["name"].lower(): c["name"] for c in columns if str(c.get("type", "")).lower() in ("string", "varchar")}
    grouped = {c.name.lower() for c in tree.args["group"].find_all(exp.Column)}
    by_place = {int(e.this) for e in tree.args["group"].expressions if isinstance(e, exp.Literal) and e.is_int}
    for place, e in enumerate(tree.expressions, 1):
        if not (isinstance(e, exp.Alias) and isinstance(e.this, exp.Column) and e.this.name.lower() in numbers):
            continue
        number = e.this.name
        right = next((texts[w] for w in e.alias.lower().split("_") if w in texts), None)
        if right and (place in by_place or grouped & {number.lower(), e.alias.lower()}):
            new = tree.copy()
            for c in list(new.find_all(exp.Column)):
                if c.name.lower() == number.lower() and not c.find_ancestor(exp.AggFunc):
                    c.set("this", exp.to_identifier(right))
            return f"{number} is a number, not the name of a {right}. The name is in the column {right}", new
    return None


def missed(question: str, sql: str, describe: Describe) -> str:
    """What the query does otherwise than the question says. Empty: nothing that we can tell."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    if flat := _by_degrees(tree):
        return flat
    used = {f"lakehouse.{t.db}.{t.name}": (t.db, t.name) for t in tree.find_all(exp.Table) if t.db}
    tables = {name: describe(*t) for name, t in list(used.items())[:4]}
    if found_number := _number_as_name(tree, tables):
        wrong, new = found_number
        right = new.sql(dialect="duckdb")
        rest = missed(question, right, describe)
        return "; ".join(x for x in (wrong, reason(rest), f"{WHOLE}{better(rest) or right}") if x)
    edits: Edits = []
    if added := _added_up(tree, tables, edits):  # its condition is the period, too
        whole = _corrected(tree, edits) if edits else ""
        return added + (f"; {WHOLE}{whole}" if whole else "")
    if compared := _set_against(tree, tables):
        return compared
    checked = (
        _period(question, tree, tables, edits),
        _direction(question, tree, tables),
        _by_change(question, tree, tables),
        _own_choice(question, tree, edits),
        _kept_apart(question, tree, tables, edits),
    )
    found = [x for x in checked if x]
    if len(found) == len(edits) and edits and (whole := _corrected(tree, edits)):
        found.append(f"{WHOLE}{whole}")
    return "; ".join(found)


def older_change(question: str, sql: str, describe: Describe, run: Callable[[str], list[list[Any]]]) -> str:
    """The change against the year before, read from the rows of a year that is not the newest. A small model took the
    changes in the rows of 2024 for those from 2024 to 2025 (ADR-0220)."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    sources = [t for t in tree.find_all(exp.Table) if t.db]
    if not isinstance(tree, exp.Select) or len(sources) != 1:
        return ""
    columns = describe(sources[0].db, sources[0].name)
    against = {
        c["name"].lower() for c in columns if re.search(r"\b(the|a) year before\b", str(c.get("doc") or ""), re.I)
    }
    shown = [c.name for e in tree.expressions for c in e.find_all(exp.Column) if _RELATIVE.search(c.name)]
    change = next((n for n in shown if n.lower() in against), None)
    key = next((c["name"] for c in columns if _PERIOD_KEY.search(c["name"])), None)
    where = tree.args.get("where")
    if not (change and key and where):
        return ""
    years = {
        int(e.expression.this)
        for e in where.find_all(exp.EQ)
        if e.this.name.lower() == key.lower() and isinstance(e.expression, exp.Literal) and e.expression.is_int
    }
    if len(years) != 1 or str(year := years.pop()) in question:
        return ""
    newest = run(f"SELECT max({key}) FROM lakehouse.{sources[0].db}.{sources[0].name}")  # noqa: S608
    if not newest or newest[0][0] is None or int(newest[0][0]) <= year:
        return ""
    return (
        f"{change} in the rows of {year} is the change from {year - 1} to {year}. The change from {year} to {year + 1} "
        f"is in the rows with {key} = {year + 1}"
    )


def _is_stock(c: Column, name: str) -> bool:
    return bool((_STOCK.search(c["name"]) and _BY_PERIOD.search(name)) or _NEVER_ADD.search(str(c.get("doc") or "")))


def _open_periods(name: str, period: str, run: Callable[[str], list[list[Any]]]) -> list[str]:
    q = f"SELECT DISTINCT {period} FROM {name} WHERE NOT {COMPLETE} ORDER BY 1 DESC LIMIT 24"  # noqa: S608
    return [str(row[0])[:10] for row in run(q)]


def unfinished(sql: str, result: dict[str, Any], describe: Describe, run: Callable[[str], list[list[Any]]]) -> str:
    """The result has a figure of a period that is not published in whole, and the query does not look at the column
    that says so. Such a year seems to have fallen. ``run`` asks the tables themselves which periods those are."""
    if COMPLETE in sql.lower():
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    for t in [t for t in tree.find_all(exp.Table) if t.db][:4]:
        columns = describe(t.db, t.name)
        if COMPLETE not in {c["name"].lower() for c in columns}:
            continue
        period = next((c["name"] for c in columns if _PERIOD_KEY.search(c["name"]) or _is_date(c)), None)
        if not period:
            continue
        name = f"lakehouse.{t.db}.{t.name}"
        # The people who are there on 30 June are not too few because the year is not over.
        kinds = {c["name"].lower(): _is_stock(c, name) for c in columns if _is_number(c) and c["name"] != period}
        asked_for = {c.name.lower() for c in tree.find_all(exp.Column)} & set(kinds)
        if asked_for and all(kinds[c] for c in asked_for):
            continue
        still_open = _open_periods(name, period, run)
        shown = {str(v)[:10] for row in result.get("rows") or [] for v in row if v is not None}
        # In the result, in the text of the query, or picked as the newest one.
        named = {str(lit.this)[:10] for lit in tree.find_all(exp.Literal) if not lit.find_ancestor(exp.LT, exp.NEQ)}
        newest = any(period.lower() in {c.name.lower() for c in m.find_all(exp.Column)} for m in tree.find_all(exp.Max))
        found = [p for p in still_open if p in shown | named] or (still_open[:1] if newest else [])
        if found:
            add = (
                f"take {period} = (SELECT max({period}) FROM {name} WHERE {COMPLETE})"
                if newest  # with WHERE is_complete alone, the newest one and a complete one exclude each other
                else f"add WHERE {COMPLETE} to the query"
            )
            return (
                f"{period} {found[0]} is not published in whole in {name}, so its figures are too low. Do not "
                f"compare it with others: {add}, or say in the answer that {found[0]} is not complete"
            )
    return ""


_DAYS = {"year": 365, "quarter": 91, "month": 30, "week": 7, "day": 1}
_WHOLE = 0.92  # of the period must be in the data: eleven of twelve months are too few, 360 of 365 days are not
_TOO_LONG = 1.2  # times the period, and three days: thirteen months can be a way to count, fourteen of twelve are not
_COMPARES = re.compile(
    r"\b(compar\w*|versus|vs|than|before|previous|prior|chang\w*|gr[eo]w\w*|rose|rise\w*|increas\w*|decreas\w*|trend\w*)\b",
    re.I,
)


def _since(tree: exp.Expression) -> list[tuple[exp.Expression, exp.Column, exp.Expression]]:
    """Conditions that a column is after a fixed time, with the column and the time."""
    found = []
    for c in tree.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE):
        sides = (c.this, c.expression) if isinstance(c, (exp.GT, exp.GTE)) else (c.expression, c.this)
        if isinstance(sides[0], exp.Column) and not sides[1].find(exp.Column, exp.Query, exp.Subquery):
            found.append((c, *sides))
    return found


def _bounds(tree: exp.Expression) -> list[exp.Expression]:
    """All conditions that can bound a day."""
    return list(tree.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.Between, exp.In, exp.Case))


def ends_early(question: str, sql: str, describe: Describe, run: Callable[[str], list[list[Any]]]) -> str:
    """The question is about the last year, and the query begins at a day that is not a year before the end of the data.
    Counted from today in data that ends months ago it is shorter (ADR-0205). Counted from a day that the model made up
    it can be twice as long (ADR-0224). ``run`` asks the table for its last day."""
    m = PERIOD.search(question)
    if not m:
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    count, unit = _length(m), m[2].lower()
    for t in [t for t in tree.find_all(exp.Table) if t.db][:4]:
        name, dates = f"lakehouse.{t.db}.{t.name}", {c["name"].lower() for c in describe(t.db, t.name) if _is_date(c)}
        for condition, column, time in _since(tree):
            if column.name.lower() not in dates or (column.table and column.table != t.alias_or_name):
                continue
            start = f"CAST({time.sql(dialect='duckdb')} AS DATE)"
            end = f"CAST(max({column.name}) AS DATE)"
            rows = run(f"SELECT {end}, date_diff('day', {start}, {end}), {end} > CURRENT_DATE FROM {name}")  # noqa: S608
            if not rows or rows[0][0] is None or rows[0][1] is None:
                continue
            last, days = str(rows[0][0])[:10], max(int(rows[0][1]), 0)
            asked_days = _DAYS[unit] * count
            # A second condition on the day is an end, and a comparison needs the time before as well.
            alone = (
                sum(c.name.lower() == column.name.lower() for x in _bounds(tree) for c in x.find_all(exp.Column)) == 1
            )
            longer = alone and not rows[0][2] and not _COMPARES.search(question) and days > _TOO_LONG * asked_days + 3
            if days >= _WHOLE * asked_days and not longer:
                continue
            better = f"{column.sql()} > (SELECT max({column.name}) FROM {name}) - INTERVAL {count} {unit.upper()}"
            asked_for = f"{f'{count} ' if m[1] else ''}{unit}{'s' if count > 1 else ''}"
            text = (
                f"{name} ends on {last}, so this query has {days} days and not the last {asked_for}. Count from the "
                f"end of the data: {better}. Say in the answer that the data ends on {last}"
            )
            condition.replace(sqlglot.parse_one(better, read="duckdb"))
            return f"{text}; with that, the whole query is: {tree.sql(dialect='duckdb')}"
    return ""


_HOW_MANY_OF = re.compile(rf"\b(?:which|what|top|the|best|name|list)\s+(\d{{1,3}}|{'|'.join(_NUMBERS[1:])})\b", re.I)


def too_few(question: str, sql: str, result: dict[str, Any], describe: Describe) -> str:
    """The question asks for three bachelor's degrees, and the rows are bachelor and master (ADR-0237): the query groups
    by a column of which the question names one value, in place of what it asks for."""
    rows = result.get("rows") or []
    m = _HOW_MANY_OF.search(question)
    if not m or not rows or not RANKING.search(question):
        return ""
    many = int(m[1]) if m[1].isdigit() else _NUMBERS.index(m[1].lower()) + 1
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    tables = [t for t in tree.find_all(exp.Table) if t.db]
    if len(rows) < 2 or len(rows) >= many or not isinstance(tree, exp.Select) or len(tables) != 1:
        return ""
    texts = {
        c["name"].lower(): c["name"]
        for c in describe(tables[0].db, tables[0].name)
        if str(c.get("type", "")).lower() in ("string", "varchar")
    }
    for i, e in enumerate(tree.selects):
        by = e.unalias()
        if not isinstance(by, exp.Column) or by.name.lower() not in texts:
            continue
        named = _names([row[i] for row in rows if isinstance(row[i], str)], question)
        others = [n for key, n in texts.items() if key != by.name.lower()]
        if len(named) == 1 and others:
            value = exp.Literal.string(named[0]).sql("duckdb")
            whole = ""
            if len(others) == 1:
                new = tree.copy()
                for c in [c for c in new.find_all(exp.Column) if c.name.lower() == by.name.lower()]:
                    c.set("this", exp.to_identifier(others[0]))
                new = new.where(exp.EQ(this=by.copy(), expression=exp.Literal.string(named[0])), copy=False)
                whole = f"; {WHOLE}{new.sql(dialect='duckdb')}"
            return (
                f"the question asks for {many}, and there are only {len(rows)} values of {by.name}, of which it names "
                f"one. Keep only WHERE {by.name} = {value}, and make one row for each value of another column "
                f"({', '.join(others[:8])}){whole}"
            )
    return ""


# The question is about a time of its own, or about more than one.
_NAMES_TIME = re.compile(
    r"\b(\d{4}|\d{2}s|years?|decades?|when|since|ago|history|historical\w*|ever|first|over time|earl\w+|old\w*|"
    r"fell|fall\w*|drop\w*|declin\w*|gain\w*|better|worse|improv\w*)\b",
    re.I,
)
_WHOLE_PERIOD = re.compile(r"^is_(whole|complete)$", re.I)


def old_year(question: str, sql: str, describe: Describe, run: Callable[[str], list[list[Any]]], this_year: int) -> str:
    """The query takes a year that the question does not name, and the table has newer ones (ADR-0236). A small model
    takes the year in which its own knowledge ends. A year of which less than half of the rows are there, or that is
    not over, is no better one."""
    if _NAMES_TIME.search(question) or _COMPARES.search(question):
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    found = [
        c
        for c in tree.find_all(exp.EQ)
        if isinstance(c.this, exp.Column) and _PERIOD_KEY.search(c.this.name) and c.expression.is_int
    ]
    where = tree.args.get("where")
    if len(found) != 1 or not isinstance(tree, exp.Select) or not where or found[0] not in _parts(where.this):
        return ""
    condition = found[0]
    column, year = condition.this, int(condition.expression.sql())
    if year >= this_year - 1:
        return ""  # no newer year is over
    for t in [t for t in tree.find_all(exp.Table) if t.db][:4]:
        known = {c["name"].lower(): c for c in describe(t.db, t.name)}
        if column.name.lower() not in known or (column.table and column.table != t.alias_or_name):
            continue
        by = tree.args["order"].expressions[0].this if tree.args.get("order") else None
        wanted = [c.name for c in by.find_all(exp.Column) if c.name.lower() in known] if by is not None else []
        ready = [f"{c} IS NOT NULL" for c in wanted] + [c for c in known if _WHOLE_PERIOD.search(c)]
        name = f"lakehouse.{t.db}.{t.name}"
        rows = run(
            f"SELECT {column.name}, count(*) FROM {name} WHERE "  # noqa: S608
            f"{' AND '.join([f'{column.name} BETWEEN {year} AND {this_year - 1}', *ready])} GROUP BY 1 ORDER BY 1"
        )
        sizes = {int(y): int(n) for y, n in rows if y is not None}
        if newer := [y for y, n in sizes.items() if y > year and 2 * n >= sizes.get(year, 0)]:
            condition.set("expression", exp.Literal.number(max(newer)))
            return (
                f"the question names no year, and {name} has {max(newer)}, which is newer than {year}; "
                f"{WHOLE}{tree.sql(dialect='duckdb')}"
            )
    return ""


_DAY = re.compile(r"^\d{4}-\d\d-\d\d$")


def _fixed(value: exp.Expression | None) -> str:
    """A number or a day that a query compares with, as text. Empty: it is something else."""
    if isinstance(value, exp.Cast):
        value = value.this
    if isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal):
        return f"-{value.this.this}"
    if isinstance(value, exp.Literal) and (not value.is_string or _DAY.match(value.this)):
        return str(value.this)
    return ""


def beyond(question: str, sql: str, run: Callable[[str], list[list[Any]]]) -> str:
    """No row can meet a condition of the query, because the column never has that number or day (ADR-0245). A small
    model filtered on the year 2024 where the only one is 2026, got no rows five times, and said there is no data."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    tables = {t.alias_or_name.lower(): t for t in tree.find_all(exp.Table) if t.db}
    said, fixes = [], 0
    asked_for = [
        f
        for f in tree.find_all(exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
        if isinstance(f.this, exp.Column) and _fixed(f.expression) and not f.find_ancestor(exp.Not)
    ]
    for f in asked_for[:3]:
        column = f.this
        t = tables.get(column.table.lower()) if column.table else next(iter(tables.values()), None)
        if t is None or (not column.table and len(tables) != 1):
            continue
        name = f"lakehouse.{t.db}.{t.name}"
        alone = f.copy()
        alone.this.set("table", None)
        col, value = alone.this.sql(dialect="duckdb"), alone.expression.sql(dialect="duckdb")
        rows = run(
            f"SELECT count(*) FILTER ({alone.sql(dialect='duckdb')}), min({col}), max({col}), "  # noqa: S608
            f"max({col}) FILTER ({col} < {value}) FROM {name}"
        )
        if not rows or rows[0][0] or rows[0][1] is None:
            continue
        low, high, before = (str(v) for v in rows[0][1:4])
        has = f"is {low} in every row" if low == high else f"goes from {low} to {high}"
        said.append(f"{column.sql(dialect='duckdb')} {has}, and no row has {alone.sql(dialect='duckdb')}")
        # What the user asked for is not ours to change.
        if isinstance(f, exp.EQ) and _fixed(f.expression) not in question:
            instead = low if low == high else before if rows[0][3] is not None else ""
            if instead:
                f.set("expression", exp.Literal.string(instead) if _DAY.match(instead) else exp.maybe_parse(instead))
                fixes += 1
    if not said:
        return ""
    whole = f"; {WHOLE}{tree.sql(dialect='duckdb')}" if fixes == len(said) else ""
    return "; ".join(said) + whole


_LOSES = re.compile(r"\b(los(?:e|es|ing|t)|shr[iau]nk\w*|declin\w*|fell|fall\w*|drop\w*|decreas\w*)\b", re.I)
_GAINS = re.compile(r"\b(gr[eo]w\w*|gain\w*|ris(?:e|es|ing|en)|rose|increas\w*)\b", re.I)
_CHANGE = re.compile(r"change|growth", re.I)
_THE_MOST = re.compile(r"\b(most|biggest|largest|highest|fastest|strongest|steepest|top)\b", re.I)


def wrong_end(question: str, sql: str, result: dict[str, Any]) -> str:
    """The question is about those that lose the most, and the rows are those that gain the most, or the other way
    round (ADR-0245): "the most" makes a small model sort by the change from high to low."""
    loses, gains = bool(_LOSES.search(question)), bool(_GAINS.search(question))
    if loses == gains or not _THE_MOST.search(question):
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    order = tree.args.get("order")
    if not isinstance(tree, exp.Select) or not order or not tree.args.get("limit"):
        return ""
    by = order.expressions[0]
    if not _CHANGE.search(by.this.sql()) or bool(by.args.get("desc")) != loses:
        return ""
    keys = {by.this.sql().lower(), by.this.name.lower()}
    place = next(
        (
            i
            for i, e in enumerate(tree.selects)
            if e.alias_or_name.lower() in keys or any(c.sql().lower() in keys for c in e.find_all(exp.Column))
        ),
        None,
    )
    if place is None:
        return ""
    values = [row[place] for row in result.get("rows") or [] if isinstance(row[place], int | float)]
    if not values or not all(v > 0 if loses else v < 0 for v in values):
        return ""
    by.set("desc", not loses)
    by.set("nulls_first", False)
    which, end = ("lose", "gain") if loses else ("gain", "lose")
    return (
        f"the question is about those that {which} the most, and all of these {end}: sort the other way; "
        f"{WHOLE}{tree.sql(dialect='duckdb')}"
    )


# "Which cities have the longest commute, and where do most people work from home?" asks for two lists.
_FIRST_OF = re.compile(
    r"\b(most|least|fewest|highest|lowest|biggest|largest|smallest|longest|shortest|strongest|best|worst|richest|poorest|"
    r"cheapest|dearest|oldest|youngest|fastest|slowest|hottest|coldest|top)\b",
    re.I,
)


def second_list(question: str, sql: str, describe: Describe) -> tuple[str, str] | None:
    """The first rows by one figure do not say which are first in another. Where the question asks for both, and the
    query has the other figure only beside this one: its name and the query that ranks by it (ADR-0236)."""
    parts = [x for x in re.split(r"[,;:.?!]|\band\b", question) if _FIRST_OF.search(x)]
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return None
    order = tree.args.get("order")
    if len(parts) != 2 or not isinstance(tree, exp.Select) or not order or not tree.args.get("limit"):
        return None
    by, shown = order.expressions[0].this, [e.unalias() for e in tree.selects]
    figures = {
        c["name"].lower()
        for t in tree.find_all(exp.Table)
        if t.db
        for c in describe(t.db, t.name)
        if str(c.get("type", "")).lower() not in ("string", "varchar", "boolean")
    }
    if not isinstance(by, exp.Column) or by.name.lower() not in figures:
        return None

    def fits(name: str, part: str) -> int:
        return len(_stems(name.replace("_", " ")) & _stems(part))

    mine = max(parts, key=lambda x: fits(by.name, x))
    (other,) = [x for x in parts if x is not mine] or [""]
    beside = [c for c in shown if isinstance(c, exp.Column) and c.name.lower() in figures and c.name != by.name]
    best = max(beside, key=lambda c: fits(c.name, other), default=None)
    if best is None or not fits(by.name, mine) or fits(best.name, other) <= fits(best.name, mine):
        return None
    new = tree.copy()
    new.args["order"].expressions[0].set("this", best.copy())
    return best.name, new.sql(dialect="duckdb")


def ranked_by(sql: str, column: str) -> bool:
    try:
        order = sqlglot.parse_one(sql, read="duckdb").args.get("order")
    except sqlglot.errors.SqlglotError:
        return False
    return bool(order) and any(c.name.lower() == column.lower() for c in order.expressions[0].find_all(exp.Column))


_WHOLE_NUMBER = re.compile(r"^(big|small|tiny|u?big|u?huge)?int(eger)?$|^long$", re.I)
_NO_AMOUNT = re.compile(r"(^|_)(id|code|key|number|year|quarter|month|week|day|hour|rank|place)$", re.I)


def _is_amount(c: Column) -> bool:
    """A figure of the row, such as the deaths of a county: a whole number that is no key, period or rank."""
    return bool(_WHOLE_NUMBER.search(str(c.get("type", "")))) and not _NO_AMOUNT.search(c["name"])


_ONE = re.compile(r"\b(one|1|once|single|only|exactly|first|1st)\b", re.I)


def as_flag(question: str, sql: str, describe: Describe, run: Callable[[str], list[list[Any]]]) -> str:
    """A count is taken for a yes or no (ADR-0225): ``exploited = 1`` finds the makers with exactly one exploited flaw,
    or none at all, and not those with any. ``run`` asks the table for its highest count."""
    if _ONE.search(question):
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    for f in list(tree.find_all(exp.EQ))[:6]:
        column, value = f.this, f.expression
        if not isinstance(column, exp.Column) or value.sql() not in ("1", "TRUE"):
            continue
        for t in [t for t in tree.find_all(exp.Table) if t.db and column.table in ("", t.alias_or_name)][:4]:
            if not any(c["name"].lower() == column.name.lower() and _is_amount(c) for c in describe(t.db, t.name)):
                continue
            rows = run(f"SELECT max({column.name}) FROM lakehouse.{t.db}.{t.name}")  # noqa: S608
            if rows and rows[0][0] is not None and rows[0][0] > 1:
                return (
                    f"{column.name} is a count that goes up to {rows[0][0]:,}, not a yes or no. Leave out "
                    f"{f.sql(dialect='duckdb')}. To count them, use sum({column.sql()}) and not count(*); for rows "
                    f"with any, write {column.sql()} > 0"
                )
    return ""


def counted(sql: str, result: dict[str, Any], describe: Describe) -> str:
    """COUNT(deaths) where SUM(deaths) was meant. The table has the deaths of a county and year in one row, so the
    query counts rows. That is found by the result, where every place has the same number, or by the plural in the name:
    a column called flaws has a number of flaws in it."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    if not isinstance(tree, exp.Select) or not tree.args.get("group"):
        return ""
    rows, columns = result.get("rows") or [], [str(c["name"]).lower() for c in result.get("columns") or []]
    amounts = {
        c["name"].lower()
        for t in [t for t in tree.find_all(exp.Table) if t.db][:4]
        for c in describe(t.db, t.name)
        if _is_amount(c)
    }

    def meant(n: exp.Expression) -> bool:
        if not isinstance(n, exp.Count) or not isinstance(n.this, exp.Column) or n.this.name.lower() not in amounts:
            return False
        shown = next((s for s in tree.expressions if n in s.find_all(exp.Count)), None)
        at = columns.index(shown.alias_or_name.lower()) if shown and shown.alias_or_name.lower() in columns else None
        same = at is not None and len(rows) > 1 and {str(row[at]) for row in rows} == {"1"}
        return same or n.this.name.lower().endswith("s")

    wrong = [n for n in tree.find_all(exp.Count) if meant(n)]
    if not wrong:
        return ""
    right = tree.transform(lambda n: exp.Sum(this=n.this.copy()) if n in wrong else n)
    name = wrong[0].this.name
    return (
        f"{name} is a number in each row, and COUNT({name}) counts the rows. To add it up use SUM({name}): "
        f"{right.sql(dialect='duckdb')}"
    )


_TOLD_APART = re.compile(r"(^|_)(year|quarter|month|week|day|date|end)(_|$)", re.I)


def alike(sql: str, result: dict[str, Any], describe: Describe) -> str:
    """The rows cannot be told apart: three times "bachelor" with three different earnings, because the name of the
    subject was not selected. Which columns could tell them apart is said by the table. Empty: nothing to say."""
    rows, columns = result.get("rows") or [], [str(c["name"]) for c in result.get("columns") or []]
    if len(rows) < 2:
        return ""
    texts = [
        i for i in range(len(columns)) if any(isinstance(row[i], str) for row in rows) or _TOLD_APART.search(columns[i])
    ]
    labels = {tuple(str(row[i]) for i in texts) for row in rows}
    # Whole rows that are the same are a question of DISTINCT, and rows of numbers alone may be meant so.
    if not texts or len(labels) == len(rows) or len({tuple(map(str, row)) for row in rows}) < len(rows):
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    if tree.find(exp.Star) and not tree.find(exp.Count):
        return ""
    used = {c.name.lower() for c in tree.find_all(exp.Column)}
    others = [
        c["name"]
        for t in [t for t in tree.find_all(exp.Table) if t.db][:4]
        for c in describe(t.db, t.name)
        if c["name"].lower() not in used
        and (str(c.get("type", "")).lower() in ("string", "varchar") or _TOLD_APART.search(c["name"]))
    ]
    if not others:
        return ""
    same = ", ".join(columns[i] for i in texts)
    return (
        f"several rows have the same {same}, so they do not say what they are about. "
        f"Select a column that tells them apart, too: {', '.join(dict.fromkeys(others[:8]))}"
    )


_KEY_ENDS = re.compile(r"_(code|key|id)$", re.I)
CODES = 30  # that are looked up for one column


def _name_column(table: str, key: str, columns: list[Column]) -> str | None:
    """The column of a dimension that says in words what its key stands for, if one plainly does."""
    texts = [c["name"] for c in columns if str(c.get("type", "")).lower() in ("string", "varchar") and c["name"] != key]
    about = {_KEY_ENDS.sub("", key).lower(), table.lower().removeprefix("dim_")}
    for fits in (
        lambda c: c == "name" or any(c in (a, f"{a}_name") for a in about),
        lambda c: any(a.endswith(f"_{c}") for a in about),
        lambda c: c == "title" or c.endswith("_name"),
    ):
        if found := next((c for c in texts if fits(c.lower())), None):
            return str(found)
    return None


def meanings(
    sql: str,
    result: dict[str, Any],
    about: Callable[[str, str], dict[str, Any]],
    run: Callable[[str], list[list[Any]]],
) -> str:
    """What the codes in the rows stand for, where a table says which dimension explains them (ADR-0191). ``about`` is
    the description of a table with its joins. Empty: no codes, or the rows have the names already."""
    rows, columns = result.get("rows") or [], [str(c["name"]) for c in result.get("columns") or []]
    if not rows:
        return ""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    tables = {(t.db.lower(), t.name.lower()): t for t in tree.find_all(exp.Table) if t.db}
    # program_code AS program is still a code
    source = {
        e.alias_or_name.lower(): e.unalias().name.lower() for e in tree.selects if isinstance(e.unalias(), exp.Column)
    }
    shown = {str(v) for row in rows for v in row if isinstance(v, str)}
    out, done = [], set()
    for t in list(tables.values())[:4]:
        for j in about(t.db, t.name).get("joins") or []:
            ns, _, dim = str(j["table"]).partition(".")
            if j["matches"] != "one" or not dim.startswith("dim_") or (ns.lower(), dim.lower()) in tables:
                continue
            for i, column in enumerate(columns):
                if i in done or source.get(column.lower(), column.lower()) != j["column"].lower():
                    continue
                codes = list(dict.fromkeys(row[i] for row in rows if isinstance(row[i], str)))[:CODES]
                key = j["table_column"]
                if not codes or not (name := _name_column(dim, key, about(ns, dim).get("schema") or [])):
                    continue
                done.add(i)
                k, n = (exp.column(c, quoted=True) for c in (key, name))
                query = (
                    exp.select(k, n)
                    .distinct()
                    .from_(exp.table_(dim, db=ns, catalog=t.catalog or "lakehouse", quoted=True))
                    .where(k.copy().isin(*codes))
                )
                names = {str(code): str(word) for code, word in run(query.sql("duckdb")) if word is not None}
                said = [f"{c} = {names[c]}" for c in codes if c in names and names[c] not in shown | {c}]
                if said:
                    out.append(f"{column}: {'; '.join(said)}")
    out += _names_beside(tables, columns, source, rows, done, shown, about, run)
    return "\n".join(out)


def _names_beside(
    tables: dict[tuple[str, str], exp.Table],
    columns: list[str],
    source: dict[str, str],
    rows: list[list[Any]],
    done: set[int],
    shown: set[str],
    about: Callable[[str, str], dict[str, Any]],
    run: Callable[[str], list[list[Any]]],
) -> list[str]:
    """A key whose table has its name in the next column, such as maker and maker_name (ADR-0234)."""
    out = []
    for t in list(tables.values())[:4]:
        texts = {
            c["name"].lower(): c["name"]
            for c in about(t.db, t.name).get("schema") or []
            if str(c.get("type", "")).lower() in ("string", "varchar")
        }
        for i, column in enumerate(columns):
            key = source.get(column.lower(), column.lower())
            fits = (f"{key}_name", f"{_KEY_ENDS.sub('', key)}_name")
            name = next((texts[n] for n in fits if n in texts and n != key), None)
            codes = list(dict.fromkeys(row[i] for row in rows if isinstance(row[i], str)))[:CODES]
            if i in done or key not in texts or not name or not codes:
                continue
            done.add(i)
            k, n = (exp.column(c, quoted=True) for c in (texts[key], name))
            query = (
                exp.select(k, n)
                .distinct()
                .from_(exp.table_(t.name, db=t.db, catalog=t.catalog or "lakehouse", quoted=True))
                .where(k.copy().isin(*codes))
            )
            names: dict[str, set[str]] = {}
            for code, word in run(query.sql("duckdb")):
                if word is not None:
                    names.setdefault(str(code), set()).add(str(word))
            one = {code: words.pop() for code, words in names.items() if len(words) == 1}
            if said := [f"{c} = {one[c]}" for c in codes if c in one and one[c] not in shown | {c}]:
                out.append(f"{column}: {'; '.join(said)}")
    return out


def _parts(condition: exp.Expression) -> list[exp.Expression]:
    return list(condition.flatten()) if isinstance(condition, exp.And) else [condition]


def _bare(condition: exp.Expression) -> str:
    """The condition without the names of tables, to compare it."""
    tree = condition.copy()
    for c in tree.find_all(exp.Column):
        c.replace(exp.column(c.name.lower()))
    return tree.unnest().sql("duckdb")


def kept_filter(question: str, sql: str, metric: dict[str, Any]) -> str:
    """A count of things that leaves out what only a metric leaves out (ADR-0234). A small model was told that a metric
    in EUR does not say how many orders there are, and then counted them with the filter of this metric."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
        own = sqlglot.parse_one(str(metric.get("filter") or ""), read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    where = tree.args.get("where")
    tables = {f"{t.db}.{t.name}".lower() for t in tree.find_all(exp.Table)}
    if not isinstance(tree, exp.Select) or not where or str(metric["table"]).lower() not in tables:
        return ""
    theirs = {_bare(c) for c in _parts(own)}
    said = set(re.findall(r"[a-z0-9.]*[a-z0-9]", question.lower()))
    kept = [
        c
        for c in _parts(where.this)
        if _bare(c) in theirs and not any(set(str(x.this).lower().split()) & said for x in c.find_all(exp.Literal))
    ]
    if not kept:
        return ""
    rest = [c.copy() for c in _parts(where.this) if c not in kept]
    new = tree.copy()
    new.set("where", exp.Where(this=exp.and_(*rest)) if rest else None)
    what = " AND ".join(c.sql("duckdb") for c in kept)
    return (
        f"{what} belongs to the metric {metric['name']}, and the question does not leave these rows out. "
        f"Take it out; {WHOLE}{new.sql('duckdb')}"
    )


# A question in more than one part: "Is it getting worse, and which state is the worst?" (ADR-0233)
_PART = re.compile(
    r"(?:^|[,.;:?!]\s*|\band\s+|\balso\s+)(?:and\s+|also\s+|but\s+)?"
    r"(?:is|are|was|were|has|have|did|do|does|will|can|which|what|how|who|where|when|why|compare|show|list)\b",
    re.I,
)
# What a model says when it has looked at one part only.
_LATER = re.compile(
    r"\b(?:would you like|do you want|shall i|should i|let me know if you)\b[^.?!\n]*"
    r"|\bi(?:['’]d| would| will|['’]ll)? (?:still )?(?:need|have) to "
    r"(?:query|run|look|check|analy[sz]e|compare)\b[^.?!\n]*",
    re.I,
)
_SMALL_WORDS = frozenset(
    "which what where when with that this have does more most than from into like want your".split()
)


def _stems(text: str) -> set[str]:
    """Beginnings of the words, so that driving is like drive, and worst like worse."""
    return {w[:4] for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _SMALL_WORDS}


def left_open(question: str, answer: str) -> str:
    """The sentence of an answer that puts off a part of the question. Empty: there is none. An offer to do something
    that was not asked about is a courtesy."""
    if len(_PART.findall(question)) < 2:
        return ""
    asked_about = _stems(question)
    found = [m[0].strip() for m in _LATER.finditer(answer)]
    return next((f for f in found if len(_stems(f) & asked_about) > 1), "")


_ASKS_NOW = re.compile(
    r"\b(than before|than (?:it|they) (?:was|were|used)|now|today|still|recent\w*|lately|current\w*)\b", re.I
)
_YEAR = re.compile(r"(?<![\d.,-])(1[89]\d\d|20\d\d)(?![\d,]|\.\d)")


def stops_early(question: str, answer: str, sql: str, result: dict[str, Any], this_year: int) -> str:
    """The rows go on after the last year that the answer tells of (ADR-0252). A small model stops at the year in which
    its own knowledge ends, also when the newest row is the first of the result. Empty, or what the answer left out."""
    if _YEAR.search(question) or not (_ASKS_NOW.search(question) or _LOSES.search(question) or _GAINS.search(question)):
        return ""
    names = [str(c["name"]) for c in result.get("columns") or []]
    at = next((i for i, name in enumerate(names) if _PERIOD_KEY.search(name)), None)
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return ""
    order = tree.args.get("order")
    by = order.expressions[0].this if order else None
    if at is None or (by is not None and by.name.lower() != names[at].lower()):
        return ""  # a ranking can end in any year
    rows = {
        int(r[at]): r
        for r in result.get("rows") or []
        if str(r[at]).isdigit() and any(isinstance(v, int | float) for i, v in enumerate(r) if i != at)
    }
    said = {int(y) for y in _YEAR.findall(answer)} & set(rows)
    if len(said) < 2:
        return ""
    # The year that runs is not over, and an answer may leave it out
    newer = sorted((y for y in rows if y > max(said)), reverse=True)
    if not [y for y in newer if y < this_year]:
        return ""
    shown = "; ".join(", ".join(f"{n} = {v}" for n, v in zip(names, rows[y], strict=False)) for y in newer[:3])
    return f"the answer ends in {max(said)}, but the result goes on until {newer[0]}: {shown}"
