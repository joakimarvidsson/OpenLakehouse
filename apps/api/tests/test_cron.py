from datetime import UTC, datetime

import pytest
from openlakehouse.pipelines.cron import Cron, CronError, validate_timezone


def nxt(expr: str, after: str, tz: str = "UTC") -> str:
    return Cron.parse(expr).next_after(datetime.fromisoformat(after), tz).isoformat()


def test_every_minute_is_strictly_after():
    assert nxt("* * * * *", "2026-01-01T10:00:00+00:00") == "2026-01-01T10:01:00+00:00"
    assert nxt("* * * * *", "2026-01-01T10:00:30+00:00") == "2026-01-01T10:01:00+00:00"


def test_steps_ranges_lists_and_names():
    assert nxt("*/15 * * * *", "2026-01-01T10:16:00+00:00") == "2026-01-01T10:30:00+00:00"
    assert nxt("0 9-17/4 * * *", "2026-01-01T10:00:00+00:00") == "2026-01-01T13:00:00+00:00"
    assert nxt("30 6 * * mon-fri", "2026-01-02T07:00:00+00:00") == "2026-01-05T06:30:00+00:00"  # Fri → Mon
    assert nxt("0 0 1 jan,jul *", "2026-02-01T00:00:00+00:00") == "2026-07-01T00:00:00+00:00"
    assert nxt("@hourly", "2026-01-01T10:59:00+00:00") == "2026-01-01T11:00:00+00:00"
    assert nxt("0 0 * * 7", "2026-01-01T00:00:00+00:00") == "2026-01-04T00:00:00+00:00"  # 7 = Sunday


def test_day_of_month_or_day_of_week():
    # Vixie semantics: the 13th OR any Friday.
    assert nxt("0 0 13 * fri", "2026-01-03T00:00:00+00:00") == "2026-01-09T00:00:00+00:00"


def test_leap_day():
    assert nxt("0 0 29 2 *", "2026-03-01T00:00:00+00:00") == "2028-02-29T00:00:00+00:00"


def test_time_zone_and_dst():
    # 02:30 local does not exist on 2026-03-29 in Stockholm (spring forward): next is the 30th.
    assert nxt("30 2 * * *", "2026-03-28T03:00:00+01:00", "Europe/Stockholm") == "2026-03-30T00:30:00+00:00"
    # 02:30 local happens twice on 2026-10-25: fire once, on the first occurrence (CEST, UTC+2).
    assert nxt("30 2 * * *", "2026-10-24T12:00:00+00:00", "Europe/Stockholm") == "2026-10-25T00:30:00+00:00"
    assert nxt("30 2 * * *", "2026-10-25T00:30:00+00:00", "Europe/Stockholm") == "2026-10-26T01:30:00+00:00"
    assert nxt("0 8 * * *", "2026-06-01T00:00:00+00:00", "America/New_York") == "2026-06-01T12:00:00+00:00"


@pytest.mark.parametrize("bad", ["", "* * * *", "61 * * * *", "* * * * * *", "*/0 * * * *", "5-1 * * * *", "x * * * *"])
def test_invalid_expressions(bad):
    with pytest.raises(CronError):
        Cron.parse(bad)


def test_never_fires():
    with pytest.raises(CronError):
        Cron.parse("0 0 31 2 *").next_after(datetime(2026, 1, 1, tzinfo=UTC))


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        Cron.parse("* * * * *").next_after(datetime(2026, 1, 1))


def test_validate_timezone():
    assert validate_timezone("Europe/Stockholm") == "Europe/Stockholm"
    with pytest.raises(ValueError):
        validate_timezone("Mars/Olympus")


def test_backfill_windows():
    from datetime import date

    from openlakehouse.pipelines.scheduler import backfill_windows

    w = backfill_windows(date(2024, 1, 15), date(2024, 3, 10), "month")
    assert w == [
        (date(2024, 1, 15), date(2024, 1, 31)),
        (date(2024, 2, 1), date(2024, 2, 29)),
        (date(2024, 3, 1), date(2024, 3, 10)),
    ]
    assert backfill_windows(date(2024, 11, 1), date(2025, 2, 28), "month", 2) == [
        (date(2024, 11, 1), date(2024, 12, 31)),
        (date(2025, 1, 1), date(2025, 2, 28)),
    ]
    assert backfill_windows(date(2024, 1, 1), date(2024, 1, 10), "week") == [
        (date(2024, 1, 1), date(2024, 1, 7)),
        (date(2024, 1, 8), date(2024, 1, 10)),
    ]
    assert len(backfill_windows(date(2024, 1, 1), date(2024, 1, 1), "day")) == 1
    with pytest.raises(ValueError):
        backfill_windows(date(2024, 2, 1), date(2024, 1, 1), "day")
    with pytest.raises(ValueError):
        backfill_windows(date(2024, 1, 1), date(2024, 2, 1), "year")
