from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.requests import Request

from hermes_cli import web_server
from hermes_cli.dashboard_auth import routes
from hermes_cli.dashboard_auth.ws_tickets import (
    _reset_for_tests,
    consume_ticket,
    internal_ws_credential,
    mint_ticket,
)
from hermes_state import SessionDB


def _request(*, actor: str = "", principal: str = "agent-bridge") -> Request:
    headers = []
    if actor:
        headers.append((b"x-hermes-actor-id", actor.encode()))
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/ws-ticket",
            "headers": headers,
            "query_string": b"",
            "scheme": "https",
            "server": ("example.test", 443),
            "client": ("127.0.0.1", 1234),
        }
    )
    request.state.session = SimpleNamespace(
        user_id=principal,
        provider="basic",
    )
    return request


def _fake_ws(query: dict[str, str]):
    return SimpleNamespace(
        query_params=SimpleNamespace(get=lambda key, default="": query.get(key, default)),
        client=SimpleNamespace(host="127.0.0.1"),
        url=SimpleNamespace(path="/api/ws"),
    )


@pytest.fixture(autouse=True)
def _clean_ticket_store(monkeypatch):
    _reset_for_tests()
    monkeypatch.delenv("HERMES_TRUSTED_ACTOR_PRINCIPAL", raising=False)
    monkeypatch.delenv("HERMES_TRUSTED_ACTOR_HEADER", raising=False)
    monkeypatch.delenv("HERMES_REQUIRE_TRUSTED_ACTOR", raising=False)
    previous = getattr(web_server.app.state, "auth_required", False)
    web_server.app.state.auth_required = True
    yield
    web_server.app.state.auth_required = previous
    _reset_for_tests()


@pytest.mark.asyncio
async def test_service_header_mints_ticket_for_canonical_nextcloud_actor(monkeypatch):
    monkeypatch.setenv("HERMES_TRUSTED_ACTOR_PRINCIPAL", "agent-bridge")
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")

    response = await routes.api_auth_ws_ticket(_request(actor="nc:georg"))
    info = consume_ticket(response["ticket"])

    assert info["user_id"] == "nc:georg"
    assert info["provider"] == "nextcloud"


@pytest.mark.asyncio
async def test_header_is_rejected_for_wrong_principal_and_strict_requires_it(monkeypatch):
    monkeypatch.setenv("HERMES_TRUSTED_ACTOR_PRINCIPAL", "agent-bridge")
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")

    with pytest.raises(Exception) as wrong:
        await routes.api_auth_ws_ticket(
            _request(actor="nc:georg", principal="browser-user")
        )
    assert wrong.value.status_code == 403

    with pytest.raises(Exception) as missing:
        await routes.api_auth_ws_ticket(_request())
    assert missing.value.status_code == 403


def test_ws_ticket_retains_actor_and_ignores_query_override(monkeypatch):
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")
    ticket = mint_ticket(user_id="nc:georg", provider="nextcloud")
    reason, credential, identity = web_server._ws_auth_reason(
        _fake_ws({"ticket": ticket, "actor": "nc:mallory"})
    )
    assert reason is None
    assert credential == "ticket"
    assert identity["user_id"] == "nc:georg"


def test_internal_credential_carries_actor_only_on_internal_path(monkeypatch):
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")
    credential = internal_ws_credential()
    reason, kind, identity = web_server._ws_auth_reason(
        _fake_ws({"internal": credential, "actor": "nc:georg"})
    )
    assert (reason, kind, identity["user_id"]) == (
        None,
        "internal",
        "nc:georg",
    )

    ticket = mint_ticket(user_id="bridge-user", provider="basic")
    reason, _kind, identity = web_server._ws_auth_reason(
        _fake_ws({"ticket": ticket, "actor": "nc:georg"})
    )
    assert reason == "actor_required"
    assert identity == {}


def test_server_spawned_gateway_and_pub_urls_carry_actor(monkeypatch):
    monkeypatch.setattr(
        web_server.app.state, "bound_host", "127.0.0.1", raising=False
    )
    monkeypatch.setattr(web_server.app.state, "bound_port", 9119, raising=False)
    monkeypatch.setattr(web_server.app.state, "auth_required", True, raising=False)

    gateway = parse_qs(urlparse(web_server._build_gateway_ws_url("nc:georg")).query)
    sidecar = parse_qs(
        urlparse(web_server._build_sidecar_url("channel-1", "nc:georg")).query
    )

    assert gateway["actor"] == ["nc:georg"]
    assert sidecar["actor"] == ["nc:georg"]
    assert sidecar["channel"] == ["channel-1"]


@pytest.mark.asyncio
async def test_dashboard_session_resources_are_actor_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_TRUSTED_ACTOR_PRINCIPAL", "agent-bridge")
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")
    db_path = tmp_path / "state.db"
    seed = SessionDB(db_path)
    seed.create_session("georg-private", "tui", user_id="nc:georg")
    seed.create_session("anna-private", "tui", user_id="nc:anna")
    seed.close()

    monkeypatch.setattr(
        web_server,
        "_open_session_db_for_profile",
        lambda _profile=None: SessionDB(db_path),
    )
    georg = _request(actor="nc:georg")

    listed = web_server.get_sessions(georg, limit=20, min_messages=0)
    assert [row["id"] for row in listed["sessions"]] == ["georg-private"]
    assert listed["total"] == 1

    own = await web_server.get_session_detail("georg-private", georg)
    assert own["user_id"] == "nc:georg"

    for operation in (
        lambda: web_server.get_session_detail("anna-private", georg),
        lambda: web_server.rename_session_endpoint(
            "anna-private", web_server.SessionRename(title="stolen"), georg
        ),
        lambda: web_server.delete_session_endpoint("anna-private", georg),
    ):
        with pytest.raises(Exception) as hidden:
            await operation()
        assert hidden.value.status_code == 404

    verify = SessionDB(db_path)
    assert verify.get_session("anna-private")["title"] is None
    verify.close()


def test_dashboard_session_list_fails_closed_without_actor(monkeypatch):
    monkeypatch.setenv("HERMES_TRUSTED_ACTOR_PRINCIPAL", "agent-bridge")
    monkeypatch.setenv("HERMES_REQUIRE_TRUSTED_ACTOR", "1")

    with pytest.raises(Exception) as missing:
        web_server.get_sessions(_request())
    assert missing.value.status_code == 403
