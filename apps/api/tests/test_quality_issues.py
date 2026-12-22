"""Data quality issues across tables (ADR-0066): the latest result of each check decides."""

from __future__ import annotations

from datetime import timedelta

import pytest
from test_actions import auth, env, tool  # noqa: F401 — the catalog fixture


@pytest.fixture
def results(env):  # noqa: F811
    """Record results as (table, check, status, hours ago), oldest first."""
    from openlakehouse.db import PipelineRun, QualityResult, session_scope, utcnow

    def add(*rows, run_id="r1"):
        with session_scope() as db:
            if db.get(PipelineRun, run_id) is None:
                db.add(PipelineRun(id=run_id, pipeline="daily_prices", triggered_by="x"))
            for table, check, status, hours in rows:
                at = utcnow() - timedelta(hours=hours)
                bad = "0" if status == "passed" else "7"
                db.add(
                    QualityResult(
                        run_id=run_id, table_ident=table, check=check, status=status, observed=bad, expected="0", at=at
                    )
                )
                db.flush()
            db.commit()

    return add


T = "gld_markets.daily_close"


def _issues(env, user="vic", **params):  # noqa: F811
    r = env["client"].get("/api/catalog/quality-issues", params=params, headers=auth(env, user))
    assert r.status_code == 200, r.text
    return r.json()


def test_only_checks_whose_latest_result_did_not_pass_are_issues(env, results):  # noqa: F811
    assert _issues(env) == []
    results(
        (T, "fixed", "failed", 9),
        (T, "fixed", "passed", 1),
        (T, "nulls", "failed", 50),
        (T, "nulls", "passed", 40),
        (T, "nulls", "failed", 30),
        (T, "nulls", "failed", 6),
        (T, "fresh", "warning", 2),
        ("gld_markets.dropped", "nulls", "failed", 1),
        ("dev:" + T, "nulls", "failed", 1),
        (T, "ancient", "failed", 24 * 60),
    )
    got = _issues(env)
    assert [(i["check"], i["status"]) for i in got] == [("nulls", "failed"), ("fresh", "warning")]
    first = got[0]
    assert (first["namespace"], first["table"], first["pipeline"], first["run_id"]) == (
        *T.split("."),
        "daily_prices",
        "r1",
    )
    assert (first["observed"], first["expected"]) == ("7", "0")
    assert first["since"] < first["at"]  # since the failure 30 hours ago, not the one before it last passed
    from datetime import UTC, datetime

    since = datetime.fromisoformat(first["since"])
    since = since if since.tzinfo else since.replace(tzinfo=UTC)
    assert 29 < (datetime.now(UTC) - since).total_seconds() / 3600 < 31
    assert {i["check"] for i in _issues(env, days=90)} == {"nulls", "fresh", "ancient"}


def test_the_mcp_tool_returns_the_same_issues(env, results):  # noqa: F811
    results((T, "nulls", "failed", 1))
    r = tool(env, env["sessions"]["vic"], "list_quality_issues")["result"]
    assert [i["check"] for i in r["structuredContent"]["issues"]] == ["nulls"]


def test_signing_in_is_required(env):  # noqa: F811
    assert env["client"].get("/api/catalog/quality-issues").status_code == 401
