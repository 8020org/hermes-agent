from __future__ import annotations

import pytest

from gateway.session_context import get_session_env
from tui_gateway import server


@pytest.fixture(autouse=True)
def _clean_sessions(monkeypatch):
    previous = dict(server._sessions)
    server._sessions.clear()
    monkeypatch.setattr(server, "_schedule_agent_build", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        server, "_claim_active_session_slot", lambda *args, **kwargs: (None, None)
    )
    yield
    server._sessions.clear()
    server._sessions.update(previous)


def test_create_uses_connection_actor_and_ignores_rpc_override(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_completion_cwd", lambda params=None: str(tmp_path))
    token = server.bind_request_actor("nc:georg")
    try:
        response = server._methods["session.create"](
            "r1", {"actor_id": "nc:mallory", "user_id": "nc:mallory"}
        )
        sid = response["result"]["session_id"]
        assert server._sessions[sid]["user_id"] == "nc:georg"

        context = server._set_session_context(server._sessions[sid]["session_key"])
        try:
            assert get_session_env("HERMES_SESSION_USER_ID") == "nc:georg"
        finally:
            server._clear_session_context(context)
    finally:
        server.reset_request_actor(token)


def test_live_session_read_and_mutation_fail_closed_for_other_actor():
    server._sessions["georg-live"] = {
        "session_key": "stored-georg",
        "user_id": "nc:georg",
        "history": [],
        "history_lock": __import__("threading").Lock(),
    }
    token = server.bind_request_actor("nc:anna")
    try:
        session, error = server._sess_nowait({"session_id": "georg-live"}, "r1")
        assert session is None
        assert error["error"]["message"] == "session not found"

        active = server._methods["session.active_list"]("r2", {})
        assert active["result"]["sessions"] == []

        close = server._methods["session.close"](
            "r3", {"session_id": "georg-live", "actor_id": "nc:georg"}
        )
        assert close["error"]["message"] == "session not found"
    finally:
        server.reset_request_actor(token)


def test_persist_list_resume_and_delete_are_actor_scoped(monkeypatch, tmp_path):
    class FakeDB:
        def __init__(self):
            self.created = []
            self.deleted = []

        def create_session(self, session_id, source, **kwargs):
            self.created.append((session_id, source, kwargs))

        def list_sessions_rich(self, **kwargs):
            return [
                {"id": "g", "source": "tui", "user_id": "nc:georg"},
                {"id": "a", "source": "tui", "user_id": "nc:anna"},
            ]

        def get_session(self, session_id):
            return {
                "id": session_id,
                "source": "tui",
                "user_id": "nc:georg",
                "cwd": str(tmp_path),
            }

        def get_session_by_title(self, title):
            return None

        def delete_session(self, session_id, sessions_dir=None):
            self.deleted.append(session_id)
            return True

    db = FakeDB()
    monkeypatch.setattr(server, "_get_db", lambda: db)
    monkeypatch.setattr(server, "_resolve_model", lambda: "test-model")

    session = {
        "session_key": "stored",
        "source": "tui",
        "user_id": "nc:georg",
        "cwd": str(tmp_path),
        "explicit_cwd": False,
    }
    server._ensure_session_db_row(session)
    assert db.created[0][2]["user_id"] == "nc:georg"

    anna = server.bind_request_actor("nc:anna")
    try:
        listed = server._methods["session.list"]("r1", {"limit": 20})
        assert [row["id"] for row in listed["result"]["sessions"]] == ["a"]

        resumed = server._methods["session.resume"]("r2", {"session_id": "g"})
        assert resumed["error"]["message"] == "session not found"

        deleted = server._methods["session.delete"]("r3", {"session_id": "g"})
        assert deleted["error"]["message"] == "session not found"
        assert db.deleted == []
    finally:
        server.reset_request_actor(anna)


def test_strict_mode_requires_actor_even_without_connection_context(monkeypatch):
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")
    response = server._methods["session.create"]("r1", {})
    assert response["error"]["message"] == "trusted actor required"


def test_server_spawned_tui_child_inherits_actor_from_environment(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")
    monkeypatch.setenv("HERMES_SESSION_USER_ID", "nc:georg")
    monkeypatch.setattr(server, "_completion_cwd", lambda params=None: str(tmp_path))

    response = server._methods["session.create"]("r1", {})
    sid = response["result"]["session_id"]
    assert server._sessions[sid]["user_id"] == "nc:georg"
