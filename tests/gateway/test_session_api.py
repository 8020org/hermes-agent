"""Focused tests for API server session-control endpoints."""

from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from hermes_state import SessionDB


@pytest.fixture
def session_db(tmp_path):
    db = SessionDB(tmp_path / "state.db")
    try:
        yield db
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


@pytest.fixture
def adapter(session_db):
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._session_db = session_db
    return adapter


@pytest.fixture
def auth_adapter(session_db):
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": "sk-test"}))
    adapter._session_db = session_db
    return adapter


@pytest.fixture
def actor_adapter(session_db):
    adapter = APIServerAdapter(PlatformConfig(
        enabled=True,
        extra={
            "key": "sk-test",
            "trusted_actor_header": "X-8020-Actor",
        },
    ))
    adapter._session_db = session_db
    return adapter


def _actor_headers(actor: str) -> dict[str, str]:
    return {
        "Authorization": "Bearer sk-test",
        "X-8020-Actor": actor,
    }


def _create_session_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application()
    app.router.add_get("/v1/capabilities", adapter._handle_capabilities)
    app.router.add_get("/api/sessions", adapter._handle_list_sessions)
    app.router.add_post("/api/sessions", adapter._handle_create_session)
    app.router.add_get("/api/sessions/{session_id}", adapter._handle_get_session)
    app.router.add_patch("/api/sessions/{session_id}", adapter._handle_patch_session)
    app.router.add_delete("/api/sessions/{session_id}", adapter._handle_delete_session)
    app.router.add_get("/api/sessions/{session_id}/messages", adapter._handle_session_messages)
    app.router.add_post("/api/sessions/{session_id}/fork", adapter._handle_fork_session)
    app.router.add_post("/api/sessions/{session_id}/chat", adapter._handle_session_chat)
    app.router.add_post("/api/sessions/{session_id}/chat/stream", adapter._handle_session_chat_stream)
    app.router.add_post("/v1/chat/completions", adapter._handle_chat_completions)
    return app


@pytest.mark.asyncio
async def test_capabilities_advertises_session_control_surface(adapter):
    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.get("/v1/capabilities")
        assert resp.status == 200
        data = await resp.json()

    features = data["features"]
    assert features["session_resources"] is True
    assert features["session_chat"] is True
    assert features["session_chat_streaming"] is True
    assert features["session_fork"] is True
    assert features["admin_config_rw"] is False
    assert features["memory_write_api"] is False
    assert features["skills_api"] is True
    assert features["realtime_voice"] is False
    assert data["endpoints"]["sessions"] == {"method": "GET", "path": "/api/sessions"}
    assert data["endpoints"]["session_chat_stream"] == {
        "method": "POST",
        "path": "/api/sessions/{session_id}/chat/stream",
    }


@pytest.mark.asyncio
async def test_run_agent_binds_api_session_context_for_tool_env(adapter, monkeypatch):
    """API-server request sessions should reach tools and terminal subprocess env."""
    monkeypatch.setenv("HERMES_SESSION_ID", "stale-session")
    observed = {}

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self, session_id: str):
            self.session_id = session_id

        def run_conversation(self, user_message, conversation_history, task_id):
            from gateway.session_context import get_session_env
            from tools.environments.local import _make_run_env

            observed["task_id"] = task_id
            observed["context_session_id"] = get_session_env("HERMES_SESSION_ID")
            observed["context_platform"] = get_session_env("HERMES_SESSION_PLATFORM")
            observed["context_session_key"] = get_session_env("HERMES_SESSION_KEY")
            observed["context_user_id"] = get_session_env("HERMES_SESSION_USER_ID")
            observed["child_session_id"] = _make_run_env({}).get("HERMES_SESSION_ID")
            observed["child_user_id"] = _make_run_env({}).get("HERMES_SESSION_USER_ID")
            return {"final_response": "ok"}

    def fake_create_agent(**kwargs):
        return FakeAgent(kwargs["session_id"])

    monkeypatch.setattr(adapter, "_create_agent", fake_create_agent)

    result, usage = await adapter._run_agent(
        user_message="hello",
        conversation_history=[],
        session_id="request-session",
        gateway_session_key="request-key",
        user_id="nc:georg",
    )

    assert result["session_id"] == "request-session"
    assert usage == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    assert observed == {
        "task_id": "request-session",
        "context_session_id": "request-session",
        "context_platform": "api_server",
        "context_session_key": "request-key",
        "context_user_id": "nc:georg",
        "child_session_id": "request-session",
        "child_user_id": "nc:georg",
    }


@pytest.mark.asyncio
async def test_session_crud_and_message_history(adapter, session_db):
    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        create_resp = await cli.post("/api/sessions", json={"title": "Mobile chat", "model": "test-model"})
        assert create_resp.status == 201
        created = await create_resp.json()
        session_id = created["session"]["id"]
        assert created["object"] == "hermes.session"
        assert created["session"]["title"] == "Mobile chat"

        session_db.append_message(session_id, "user", "hello from phone")
        session_db.append_message(session_id, "assistant", "hello from hermes")

        list_resp = await cli.get("/api/sessions?limit=10&offset=0")
        assert list_resp.status == 200
        listed = await list_resp.json()
        assert listed["object"] == "list"
        assert [s["id"] for s in listed["data"]] == [session_id]
        assert listed["data"][0]["message_count"] == 2

        get_resp = await cli.get(f"/api/sessions/{session_id}")
        assert get_resp.status == 200
        got = await get_resp.json()
        assert got["session"]["id"] == session_id
        assert got["session"]["message_count"] == 2

        messages_resp = await cli.get(f"/api/sessions/{session_id}/messages")
        assert messages_resp.status == 200
        messages = await messages_resp.json()
        assert messages["object"] == "list"
        assert [m["role"] for m in messages["data"]] == ["user", "assistant"]
        assert messages["data"][0]["content"] == "hello from phone"

        patch_resp = await cli.patch(f"/api/sessions/{session_id}", json={"title": "Renamed"})
        assert patch_resp.status == 200
        patched = await patch_resp.json()
        assert patched["session"]["title"] == "Renamed"

        delete_resp = await cli.delete(f"/api/sessions/{session_id}")
        assert delete_resp.status == 200
        deleted = await delete_resp.json()
        assert deleted == {"object": "hermes.session.deleted", "id": session_id, "deleted": True}
        assert session_db.get_session(session_id) is None


@pytest.mark.asyncio
async def test_session_messages_follow_compression_tip(adapter, session_db):
    source_id = session_db.create_session("source-session", "api_server")
    session_db.append_message(source_id, "user", "before compression")
    session_db.end_session(source_id, "compression")
    session_db.create_session("tip-session", "api_server", parent_session_id=source_id)
    session_db.replace_messages(source_id, [])
    session_db.append_message("tip-session", "user", "after compression")

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        messages_resp = await cli.get(f"/api/sessions/{source_id}/messages")
        assert messages_resp.status == 200
        messages = await messages_resp.json()

    assert messages["object"] == "list"
    assert messages["session_id"] == "tip-session"
    assert [m["content"] for m in messages["data"]] == ["after compression"]


@pytest.mark.asyncio
async def test_trusted_actor_mode_requires_valid_actor_header(actor_adapter):
    app = _create_session_app(actor_adapter)
    async with TestClient(TestServer(app)) as cli:
        missing = await cli.get(
            "/api/sessions",
            headers={"Authorization": "Bearer sk-test"},
        )
        invalid = await cli.get(
            "/api/sessions",
            headers={
                "Authorization": "Bearer sk-test",
                "X-8020-Actor": "x" * 257,
            },
        )
        missing_data = await missing.json()
        invalid_data = await invalid.json()

    assert missing.status == 403
    assert missing_data["error"]["code"] == "trusted_actor_required"
    assert invalid.status == 400
    assert invalid_data["error"]["code"] == "invalid_trusted_actor"


@pytest.mark.asyncio
async def test_trusted_actor_create_and_list_are_owner_scoped(actor_adapter, session_db):
    app = _create_session_app(actor_adapter)
    async with TestClient(TestServer(app)) as cli:
        georg_create = await cli.post(
            "/api/sessions",
            json={"id": "georg-session", "title": "Georg private"},
            headers=_actor_headers("nc:georg"),
        )
        anna_create = await cli.post(
            "/api/sessions",
            json={"id": "anna-session", "title": "Anna private"},
            headers=_actor_headers("nc:anna"),
        )
        georg_list = await cli.get(
            "/api/sessions", headers=_actor_headers("nc:georg")
        )
        anna_list = await cli.get(
            "/api/sessions", headers=_actor_headers("nc:anna")
        )
        georg_list_data = await georg_list.json()
        anna_list_data = await anna_list.json()

    assert georg_create.status == 201
    assert anna_create.status == 201
    assert session_db.get_session("georg-session")["user_id"] == "nc:georg"
    assert session_db.get_session("anna-session")["user_id"] == "nc:anna"
    assert [s["id"] for s in georg_list_data["data"]] == ["georg-session"]
    assert [s["id"] for s in anna_list_data["data"]] == ["anna-session"]


@pytest.mark.asyncio
async def test_trusted_actor_can_get_patch_and_delete_own_session(
    actor_adapter, session_db,
):
    session_db.create_session("owned", "api_server", user_id="nc:georg")
    app = _create_session_app(actor_adapter)
    async with TestClient(TestServer(app)) as cli:
        get_response = await cli.get(
            "/api/sessions/owned", headers=_actor_headers("nc:georg")
        )
        patch_response = await cli.patch(
            "/api/sessions/owned",
            json={"title": "Mine"},
            headers=_actor_headers("nc:georg"),
        )
        delete_response = await cli.delete(
            "/api/sessions/owned", headers=_actor_headers("nc:georg")
        )
        get_data = await get_response.json()
        patch_data = await patch_response.json()
        delete_data = await delete_response.json()

    assert get_response.status == 200
    assert get_data["session"]["user_id"] == "nc:georg"
    assert patch_response.status == 200
    assert patch_data["session"]["title"] == "Mine"
    assert delete_response.status == 200
    assert delete_data["deleted"] is True
    assert session_db.get_session("owned") is None


@pytest.mark.asyncio
async def test_foreign_session_operations_match_missing_404(
    actor_adapter, session_db,
):
    session_db.create_session("anna-private", "api_server", user_id="nc:anna")
    session_db.append_message("anna-private", "user", "secret")
    mock_run = AsyncMock()
    app = _create_session_app(actor_adapter)

    async def _request(cli, operation: str, session_id: str):
        headers = _actor_headers("nc:georg")
        if operation == "get":
            return await cli.get(f"/api/sessions/{session_id}", headers=headers)
        if operation == "messages":
            return await cli.get(f"/api/sessions/{session_id}/messages", headers=headers)
        if operation == "chat":
            return await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "hello"},
                headers=headers,
            )
        if operation == "fork":
            return await cli.post(
                f"/api/sessions/{session_id}/fork", json={}, headers=headers
            )
        if operation == "patch":
            return await cli.patch(
                f"/api/sessions/{session_id}",
                json={"title": "stolen"},
                headers=headers,
            )
        if operation == "delete":
            return await cli.delete(f"/api/sessions/{session_id}", headers=headers)
        raise AssertionError(operation)

    with patch.object(actor_adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            for operation in ("get", "messages", "chat", "fork", "patch", "delete"):
                foreign = await _request(cli, operation, "anna-private")
                missing = await _request(cli, operation, "does-not-exist")
                assert foreign.status == missing.status == 404
                foreign_error = (await foreign.json())["error"]
                missing_error = (await missing.json())["error"]
                assert foreign_error["code"] == missing_error["code"] == "session_not_found"

    mock_run.assert_not_awaited()
    assert session_db.get_session("anna-private")["title"] is None
    assert [m["content"] for m in session_db.get_messages("anna-private")] == ["secret"]


@pytest.mark.asyncio
async def test_actor_resume_and_fork_follow_owned_compression_tip(
    actor_adapter, session_db,
):
    session_db.create_session("georg-root", "api_server", user_id="nc:georg")
    session_db.append_message("georg-root", "user", "before")
    session_db.end_session("georg-root", "compression")
    session_db.create_session(
        "georg-tip",
        "api_server",
        user_id="nc:georg",
        parent_session_id="georg-root",
    )
    session_db.append_message("georg-tip", "assistant", "after")

    mock_run = AsyncMock(return_value=(
        {"final_response": "continued", "session_id": "georg-tip"},
        {"total_tokens": 1},
    ))
    app = _create_session_app(actor_adapter)
    with patch.object(actor_adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            messages = await cli.get(
                "/api/sessions/georg-root/messages",
                headers=_actor_headers("nc:georg"),
            )
            chat = await cli.post(
                "/api/sessions/georg-root/chat",
                json={"message": "continue"},
                headers=_actor_headers("nc:georg"),
            )
            fork = await cli.post(
                "/api/sessions/georg-root/fork",
                json={"id": "georg-fork"},
                headers=_actor_headers("nc:georg"),
            )
            messages_data = await messages.json()

    assert messages.status == 200
    assert messages_data["session_id"] == "georg-tip"
    assert chat.status == 200
    assert chat.headers["X-Hermes-Session-Id"] == "georg-tip"
    _, chat_kwargs = mock_run.call_args
    assert chat_kwargs["session_id"] == "georg-tip"
    assert chat_kwargs["user_id"] == "nc:georg"
    assert [m["content"] for m in chat_kwargs["conversation_history"]] == ["after"]
    assert fork.status == 201
    fork_row = session_db.get_session("georg-fork")
    assert fork_row["parent_session_id"] == "georg-tip"
    assert fork_row["user_id"] == "nc:georg"


@pytest.mark.asyncio
async def test_actor_resume_rejects_cross_owner_compression_tip(
    actor_adapter, session_db,
):
    session_db.create_session("owned-root", "api_server", user_id="nc:georg")
    session_db.set_session_title("owned-root", "Georg root")
    session_db.end_session("owned-root", "compression")
    session_db.create_session(
        "foreign-tip",
        "api_server",
        user_id="nc:anna",
        parent_session_id="owned-root",
    )
    session_db.set_session_title("foreign-tip", "Anna secret title")
    session_db.append_message("foreign-tip", "assistant", "anna secret")

    app = _create_session_app(actor_adapter)
    async with TestClient(TestServer(app)) as cli:
        response = await cli.get(
            "/api/sessions/owned-root/messages",
            headers=_actor_headers("nc:georg"),
        )
        listing = await cli.get(
            "/api/sessions", headers=_actor_headers("nc:georg")
        )
        response_data = await response.json()
        listing_data = await listing.json()

    assert response.status == 404
    assert response_data["error"]["code"] == "session_not_found"
    assert [(row["id"], row["title"]) for row in listing_data["data"]] == [
        ("owned-root", "Georg root")
    ]


def test_list_sessions_rich_filters_actor_in_both_query_paths(session_db):
    session_db.create_session("georg", "api_server", user_id="nc:georg")
    session_db.create_session("anna", "api_server", user_id="nc:anna")

    plain = session_db.list_sessions_rich(user_id="nc:georg")
    active = session_db.list_sessions_rich(
        user_id="nc:georg", order_by_last_active=True
    )

    assert [row["id"] for row in plain] == ["georg"]
    assert [row["id"] for row in active] == ["georg"]


@pytest.mark.asyncio
async def test_v1_continuation_is_actor_scoped_and_follows_compression_tip(
    actor_adapter, session_db,
):
    session_db.create_session("root", "api_server", user_id="nc:georg")
    session_db.end_session("root", "compression")
    session_db.create_session(
        "tip",
        "api_server",
        user_id="nc:georg",
        parent_session_id="root",
    )
    session_db.append_message("tip", "assistant", "tip answer")
    session_db.create_session("anna", "api_server", user_id="nc:anna")

    mock_run = AsyncMock(return_value=(
        {"final_response": "ok", "session_id": "tip"},
        {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
    ))
    app = _create_session_app(actor_adapter)
    body = {"model": "hermes-agent", "messages": [{"role": "user", "content": "next"}]}
    with patch.object(actor_adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            owner = await cli.post(
                "/v1/chat/completions",
                json=body,
                headers={**_actor_headers("nc:georg"), "X-Hermes-Session-Id": "root"},
            )
            foreign = await cli.post(
                "/v1/chat/completions",
                json=body,
                headers={**_actor_headers("nc:georg"), "X-Hermes-Session-Id": "anna"},
            )
            missing = await cli.post(
                "/v1/chat/completions",
                json=body,
                headers={**_actor_headers("nc:georg"), "X-Hermes-Session-Id": "missing"},
            )
            foreign_data = await foreign.json()
            missing_data = await missing.json()

    assert owner.status == 200
    _, kwargs = mock_run.call_args
    assert kwargs["session_id"] == "tip"
    assert kwargs["user_id"] == "nc:georg"
    assert [m["content"] for m in kwargs["conversation_history"]] == ["tip answer"]
    assert foreign.status == missing.status == 404
    assert foreign_data["error"]["code"] == "session_not_found"
    assert missing_data["error"]["code"] == "session_not_found"


@pytest.mark.asyncio
async def test_v1_derived_session_ids_are_actor_scoped(actor_adapter):
    captured_ids = []

    async def fake_run(**kwargs):
        captured_ids.append(kwargs["session_id"])
        return {
            "final_response": "ok",
            "session_id": kwargs["session_id"],
        }, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    app = _create_session_app(actor_adapter)
    body = {"model": "hermes-agent", "messages": [{"role": "user", "content": "same first turn"}]}
    with patch.object(actor_adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            georg = await cli.post(
                "/v1/chat/completions", json=body, headers=_actor_headers("nc:georg")
            )
            anna = await cli.post(
                "/v1/chat/completions", json=body, headers=_actor_headers("nc:anna")
            )

    assert georg.status == anna.status == 200
    assert len(captured_ids) == 2
    assert captured_ids[0] != captured_ids[1]


@pytest.mark.asyncio
async def test_session_fork_uses_current_sessiondb_branch_primitives(adapter, session_db):
    source_id = session_db.create_session("source-session", "api_server", model="test-model")
    session_db.set_session_title(source_id, "Original")
    session_db.append_message(source_id, "user", "first path")
    session_db.append_message(source_id, "assistant", "answer")

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(f"/api/sessions/{source_id}/fork", json={"title": "Alternative"})
        assert resp.status == 201
        payload = await resp.json()

    fork = payload["session"]
    assert payload["object"] == "hermes.session"
    assert fork["id"] != source_id
    assert fork["parent_session_id"] == source_id
    assert fork["title"] == "Alternative"
    assert [m["content"] for m in session_db.get_messages(fork["id"])] == ["first path", "answer"]
    assert session_db.get_session(source_id)["end_reason"] == "branched"


@pytest.mark.asyncio
async def test_session_chat_loads_history_and_preserves_session_headers(auth_adapter, session_db):
    session_id = session_db.create_session("chat-session", "api_server")
    session_db.set_session_title(session_id, "Chat")
    session_db.append_message(session_id, "user", "earlier")
    session_db.append_message(session_id, "assistant", "prior answer")

    mock_run = AsyncMock(return_value=({"final_response": "fresh answer", "session_id": session_id}, {"total_tokens": 3}))
    app = _create_session_app(auth_adapter)
    with patch.object(auth_adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "next", "system_message": "stay focused"},
                headers={"Authorization": "Bearer sk-test", "X-Hermes-Session-Key": "client-42"},
            )
            assert resp.status == 200
            payload = await resp.json()

    assert resp.headers["X-Hermes-Session-Id"] == session_id
    assert resp.headers["X-Hermes-Session-Key"] == "client-42"
    assert payload["object"] == "hermes.session.chat.completion"
    assert payload["session_id"] == session_id
    assert payload["message"]["role"] == "assistant"
    assert payload["message"]["content"] == "fresh answer"
    mock_run.assert_awaited_once()
    _, kwargs = mock_run.call_args
    assert kwargs["session_id"] == session_id
    assert kwargs["gateway_session_key"] == "client-42"
    assert kwargs["ephemeral_system_prompt"] == "stay focused"
    history = kwargs["conversation_history"]
    assert len(history) == 2
    assert isinstance(history[0].pop("timestamp"), (int, float))
    assert isinstance(history[1].pop("timestamp"), (int, float))
    assert history == [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "prior answer"},
    ]


@pytest.mark.asyncio
async def test_session_chat_accepts_multimodal_message(auth_adapter, session_db):
    session_id = session_db.create_session("image-session", "api_server")
    image_payload = [
        {"type": "input_text", "text": "What's in this image?"},
        {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
    ]
    expected_user_message = [
        {"type": "text", "text": "What's in this image?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]

    mock_run = AsyncMock(return_value=({"final_response": "A cat.", "session_id": session_id}, {"total_tokens": 4}))
    app = _create_session_app(auth_adapter)
    with patch.object(auth_adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": image_payload},
                headers={"Authorization": "Bearer sk-test"},
            )
            assert resp.status == 200, await resp.text()

    _, kwargs = mock_run.call_args
    assert kwargs["user_message"] == expected_user_message


@pytest.mark.asyncio
async def test_session_chat_stream_accepts_multimodal_message(adapter, session_db):
    session_id = session_db.create_session("image-stream-session", "api_server")
    image_payload = [
        {"type": "input_text", "text": "What's in this image?"},
        {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
    ]
    expected_user_message = [
        {"type": "text", "text": "What's in this image?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]
    captured_kwargs = {}

    async def fake_run(**kwargs):
        captured_kwargs.update(kwargs)
        kwargs["stream_delta_callback"]("A cat.")
        return {"final_response": "A cat.", "session_id": session_id}, {"total_tokens": 4}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": image_payload},
            )
            assert resp.status == 200, await resp.text()
            assert resp.headers["Content-Type"].startswith("text/event-stream")
            body = await resp.text()

    assert "event: assistant.completed" in body
    assert captured_kwargs["user_message"] == expected_user_message


@pytest.mark.asyncio
async def test_session_chat_stream_emits_lifecycle_events_and_keepalive_safe_shape(adapter, session_db):
    session_id = session_db.create_session("stream-session", "api_server")
    session_db.set_session_title(session_id, "Stream")

    async def fake_run(**kwargs):
        kwargs["stream_delta_callback"]("Hello")
        kwargs["stream_delta_callback"](" world")
        kwargs["tool_progress_callback"]("reasoning.available", tool_name="_thinking", preview="thinking")
        return {"final_response": "Hello world", "session_id": session_id}, {"total_tokens": 2}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "stream please"})
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("text/event-stream")
            body = await resp.text()

    assert "event: run.started" in body
    assert "event: message.started" in body
    assert "event: assistant.delta" in body
    assert "Hello world" in body
    assert "event: tool.progress" in body
    assert "event: assistant.completed" in body
    assert "event: run.completed" in body
    assert "event: done" in body


@pytest.mark.asyncio
async def test_session_chat_stream_run_completed_carries_turn_transcript(adapter, session_db):
    """run.completed must include the full interleaved turn transcript so a
    client that lost intermediate (pre-tool-call) assistant text from the live
    delta stream can reconcile without a separate /messages fetch. Refs #34703.
    """
    import json as _json

    session_id = session_db.create_session("transcript-session", "api_server")

    async def fake_run(**kwargs):
        # Stream the intermediate planning text the way a real turn would.
        kwargs["stream_delta_callback"]("Let me search for that:")
        kwargs["stream_delta_callback"]("Here is the summary.")
        result = {
            "final_response": "Here is the summary.",
            "session_id": session_id,
            "messages": [
                {"role": "user", "content": "search then summarize"},
                {
                    "role": "assistant",
                    "content": "Let me search for that:",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "web_search", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "content": "results", "tool_call_id": "call_1", "tool_name": "web_search"},
                {"role": "assistant", "content": "Here is the summary."},
            ],
        }
        return result, {"total_tokens": 6}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": "search then summarize"},
            )
            assert resp.status == 200
            body = await resp.text()

    # Pull the run.completed event payload out of the SSE body.
    run_completed_payload = None
    for block in body.split("\n\n"):
        if "event: run.completed" in block:
            for line in block.splitlines():
                if line.startswith("data: "):
                    run_completed_payload = _json.loads(line[len("data: "):])
            break
    assert run_completed_payload is not None, body
    messages = run_completed_payload.get("messages")
    assert isinstance(messages, list) and messages, run_completed_payload

    # The colon-ended intermediate text that preceded the tool call must be present.
    contents = [m.get("content") for m in messages]
    assert "Let me search for that:" in contents
    assert "Here is the summary." in contents
    # No prior-turn user message should leak into the per-turn slice.
    assert all(m.get("role") in ("assistant", "tool") for m in messages)
    # The tool call is preserved alongside the intermediate text.
    assert any(m.get("tool_calls") for m in messages)



@pytest.mark.asyncio
async def test_session_endpoints_require_auth_when_key_configured(auth_adapter):
    app = _create_session_app(auth_adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.get("/api/sessions")
        assert resp.status == 401
        body = await resp.json()
        assert body["error"]["code"] == "invalid_api_key"

        ok = await cli.get("/api/sessions", headers={"Authorization": "Bearer sk-test"})
        assert ok.status == 200
        data = await ok.json()
        assert data["object"] == "list"
        assert data["data"] == []


@pytest.mark.asyncio
async def test_session_header_rejected_without_api_key(adapter, session_db):
    session_id = session_db.create_session("unsafe-session", "api_server")
    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(
            f"/api/sessions/{session_id}/chat",
            json={"message": "hello"},
            headers={"X-Hermes-Session-Key": "client-42"},
        )
        assert resp.status == 403
        data = await resp.json()
        assert "X-Hermes-Session-Key requires API key" in data["error"]["message"]
