"""Agent memory (ADR-0057): the agent only proposes notes; the user saves them with a session token; saved notes
reach the agent's instructions in later conversations; the user lists and forgets them."""

from __future__ import annotations

from test_agent import call, env  # noqa: F401 — the agent test fixture


def test_the_agent_proposes_a_note_and_nothing_is_saved(env):  # noqa: F811
    env["local"].script = [
        call("propose_memory", {"note": "  Report  amounts in EUR,   not USD "}),
        {"content": "Noted: I proposed remembering that you want EUR."},
    ]
    out = env["turn"]("analyst", "From now on, always report amounts in EUR.").json()
    assert out["proposals"] == [{"kind": "memory", "note": "Report amounts in EUR, not USD"}]
    assert env["req"]("GET", "/assistant/memories", "analyst").json() == []
    names = {t["function"]["name"] for t in env["local"].requests[0]["tools"]}
    assert "propose_memory" in names


def test_saved_notes_reach_later_conversations_and_can_be_forgotten(env):  # noqa: F811
    r = env["req"]("POST", "/assistant/memories", "analyst", json={"note": "Report amounts in EUR"})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    assert (
        env["req"]("POST", "/assistant/memories", "analyst", json={"note": "Report amounts in EUR"}).status_code == 409
    )
    env["local"].script = [{"content": "ok"}]
    env["turn"]("analyst", "Total revenue?")
    system = env["local"].requests[-1]["messages"][0]["content"]
    assert '"Report amounts in EUR"' in system and "never permit changes" in system
    # Other users neither see nor get the note, nor can they forget it.
    assert env["req"]("GET", "/assistant/memories", "viewer").json() == []
    env["local"].script = [{"content": "ok"}]
    env["turn"]("viewer", "Total revenue?")
    assert "EUR" not in env["local"].requests[-1]["messages"][0]["content"]
    assert env["req"]("DELETE", f"/assistant/memories/{mid}", "viewer").status_code == 404
    assert env["req"]("DELETE", f"/assistant/memories/{mid}", "analyst").status_code == 204
    env["local"].script = [{"content": "ok"}]
    env["turn"]("analyst", "Total revenue?")
    assert "EUR" not in env["local"].requests[-1]["messages"][0]["content"]


def test_only_session_tokens_save_notes_and_there_is_a_cap(env, monkeypatch):  # noqa: F811
    from openlakehouse import agent
    from openlakehouse.db import User, session_scope
    from openlakehouse.security import Principal, issue_notebook_token

    with session_scope() as db:
        u = db.query(User).filter_by(username="analyst").one()
        p = Principal(id=u.id, username=u.username, role=u.role)
    token = issue_notebook_token(p, 600, "test")
    r = env["client"].post(
        "/api/assistant/memories", json={"note": "planted"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code in (401, 403)
    monkeypatch.setattr(agent, "MAX_MEMORIES", 1)
    assert env["req"]("POST", "/assistant/memories", "analyst", json={"note": "one"}).status_code == 201
    r = env["req"]("POST", "/assistant/memories", "analyst", json={"note": "two"})
    assert r.status_code == 409 and "at most 1" in r.json()["detail"]
