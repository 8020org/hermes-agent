from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent, MessageType
from gateway.run import GatewayRunner
from gateway.session import SessionSource


def _runner(bindings):
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(
        platforms={
            Platform.TELEGRAM: PlatformConfig(
                enabled=True,
                extra={"user_bindings": bindings},
            )
        }
    )
    runner.pairing_store = SimpleNamespace(is_approved=lambda *_args: False)
    runner.adapters = {}
    return runner


def _source(user_id="123456"):
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="123456",
        chat_type="dm",
        user_id=user_id,
    )


def test_authorized_telegram_actor_binding_survives_retry_auth(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "123456")
    runner = _runner({"123456": "nc:georg"})
    source = _source()

    assert runner._is_user_authorized(source) is True
    assert runner._bind_authorized_telegram_actor(source) is True
    assert source.platform_user_id == "123456"
    assert source.user_id == "nc:georg"

    # /retry and queued/busy turns re-enter authorization with this same
    # source. They must authorize using the retained raw Telegram ID and then
    # idempotently restore the same canonical actor.
    assert runner._is_user_authorized(source) is True
    assert runner._bind_authorized_telegram_actor(source) is True
    assert source.user_id == "nc:georg"


def test_configured_telegram_binding_fails_closed_when_missing(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "123456")
    runner = _runner({"999": "nc:someone-else"})
    source = _source()

    assert runner._is_user_authorized(source) is True
    assert runner._bind_authorized_telegram_actor(source) is False
    assert source.user_id == "123456"
    assert source.platform_user_id is None


def test_telegram_binding_raw_identity_is_not_serialized(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "123456")
    runner = _runner({"123456": "nc:georg"})
    source = _source()
    assert runner._bind_authorized_telegram_actor(source) is True

    restored = SessionSource.from_dict(source.to_dict())
    assert restored.user_id == "nc:georg"
    assert restored.platform_user_id is None


def test_telegram_transport_state_keeps_using_raw_identity(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "123456")
    runner = _runner({"123456": "nc:georg"})
    source = _source()
    assert runner._bind_authorized_telegram_actor(source) is True

    assert runner._telegram_transport_user_id(source) == "123456"


@pytest.mark.asyncio
async def test_retry_event_reauthorizes_raw_id_and_keeps_canonical_actor(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "123456")
    runner = _runner({"123456": "nc:georg"})
    source = _source()
    assert runner._is_user_authorized(source) is True
    assert runner._bind_authorized_telegram_actor(source) is True

    entry = SimpleNamespace(session_id="session-1", last_prompt_tokens=12)
    store = SimpleNamespace()
    runner.session_store = store
    runner._async_session_store = SimpleNamespace(
        _store=store,
        get_or_create_session=AsyncMock(return_value=entry),
        load_transcript=AsyncMock(
            return_value=[
                {"role": "user", "content": "do it"},
                {"role": "assistant", "content": "failed"},
            ]
        ),
        rewrite_transcript=AsyncMock(),
    )

    async def _retry_handler(retry_event):
        assert runner._is_user_authorized(retry_event.source) is True
        assert runner._bind_authorized_telegram_actor(retry_event.source) is True
        assert retry_event.source.platform_user_id == "123456"
        assert retry_event.source.user_id == "nc:georg"
        return "retried"

    runner._handle_message = _retry_handler
    event = MessageEvent(
        text="/retry",
        message_type=MessageType.TEXT,
        source=source,
    )

    assert await runner._handle_retry_command(event) == "retried"
    runner._async_session_store.rewrite_transcript.assert_awaited_once_with(
        "session-1", []
    )
