"""Minimal five-field cron expressions (minute hour day-of-month month day-of-week).

Supports ``*``, numbers, ranges (``1-5``), lists (``1,15``), steps (``*/15``, ``10-50/10``),
month/day names (``jan``, ``mon``) and the aliases ``@hourly``, ``@daily``, ``@weekly``,
``@monthly``, ``@yearly``. Day-of-week 0 and 7 are both Sunday. As in Vixie cron, when both
day-of-month and day-of-week are restricted, a day matches if *either* matches.

Kept dependency-free on purpose: the lite profile's scheduler needs nothing more, and the full
profile delegates scheduling to Dagster.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_ALIASES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_DAYS = {d: i for i, d in enumerate("sun mon tue wed thu fri sat".split())}
_FIELDS = [
    ("minute", 0, 59, {}),
    ("hour", 0, 23, {}),
    ("day", 1, 31, {}),
    ("month", 1, 12, _MONTHS),
    ("dow", 0, 7, _DAYS),
]
# Upper bound on the search: every valid expression fires at least once in 4 years (Feb 29).
_MAX_MINUTES = 4 * 366 * 24 * 60


class CronError(ValueError):
    pass


def _value(tok: str, names: dict[str, int], lo: int, hi: int, field: str) -> int:
    tok = tok.lower()
    v = names[tok] if tok in names else int(tok) if tok.isdigit() else None
    if v is None or not lo <= v <= hi:
        raise CronError(f"invalid {field} value {tok!r} (allowed {lo}-{hi})")
    return v


def _parse_field(spec: str, field: str, lo: int, hi: int, names: dict[str, int]) -> frozenset[int]:
    out: set[int] = set()
    for part in spec.split(","):
        if not part:
            raise CronError(f"empty element in {field}")
        rng, _, step_s = part.partition("/")
        step = 1
        if step_s:
            if not step_s.isdigit() or int(step_s) == 0:
                raise CronError(f"invalid step {step_s!r} in {field}")
            step = int(step_s)
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a_s, b_s = rng.split("-", 1)
            a, b = _value(a_s, names, lo, hi, field), _value(b_s, names, lo, hi, field)
            if a > b:
                raise CronError(f"descending range {rng!r} in {field}")
        else:
            a = _value(rng, names, lo, hi, field)
            b = hi if step_s else a
        out.update(range(a, b + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class Cron:
    expr: str
    minute: frozenset[int]
    hour: frozenset[int]
    day: frozenset[int]
    month: frozenset[int]
    dow: frozenset[int]
    day_restricted: bool
    dow_restricted: bool

    @classmethod
    def parse(cls, expr: str) -> Cron:
        raw = " ".join(expr.split())
        norm = _ALIASES.get(raw.lower(), raw)
        parts = norm.split(" ")
        if len(parts) != 5:
            raise CronError("cron expression needs 5 fields: minute hour day-of-month month day-of-week")
        sets = [_parse_field(p, f, lo, hi, n) for p, (f, lo, hi, n) in zip(parts, _FIELDS, strict=True)]
        dow = frozenset(d % 7 for d in sets[4])
        return cls(raw, sets[0], sets[1], sets[2], sets[3], dow, parts[2] != "*", parts[4] != "*")

    def _day_matches(self, dt: datetime) -> bool:
        dom = dt.day in self.day
        dow = (dt.isoweekday() % 7) in self.dow
        if self.day_restricted and self.dow_restricted:
            return dom or dow
        return dom and dow

    def next_after(self, after: datetime, tz: str = "UTC") -> datetime:
        """First fire time strictly after ``after`` (an aware datetime), evaluated in ``tz``.

        Returned in UTC. Wall-clock times skipped by a DST change do not fire; repeated ones
        fire once.
        """
        if after.tzinfo is None:
            raise ValueError("after must be timezone-aware")
        zone = ZoneInfo(tz)
        utc = ZoneInfo("UTC")
        # Walk in UTC minutes and test the local wall clock, which handles DST transitions.
        t = after.astimezone(utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(_MAX_MINUTES):
            local = t.astimezone(zone)
            if local.month not in self.month or not self._day_matches(local):
                # Jump to the next local midnight.
                nxt = (local + timedelta(days=1)).replace(hour=0, minute=0)
                t = max(nxt.astimezone(utc), t + timedelta(minutes=1))
                continue
            if local.hour not in self.hour:
                nxt = (local + timedelta(hours=1)).replace(minute=0)
                t = max(nxt.astimezone(utc), t + timedelta(minutes=1))
                continue
            if local.minute in self.minute:
                # On a repeated (fall-back) hour, only fire on the first occurrence.
                if local.fold == 1:
                    t += timedelta(minutes=1)
                    continue
                return t
            t += timedelta(minutes=1)
        raise CronError(f"{self.expr!r} never fires")


def validate_timezone(tz: str) -> str:
    try:
        ZoneInfo(tz)
    except Exception:  # noqa: BLE001 — ZoneInfoNotFoundError, ValueError on bad keys
        raise ValueError(f"unknown time zone {tz!r}") from None
    return tz
