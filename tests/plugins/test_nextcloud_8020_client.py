from __future__ import annotations

import json

import httpx

from gateway.session_context import clear_session_vars, set_session_vars
from plugins.nextcloud_8020 import client


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"result": "ok"}
        self.content = json.dumps(self._payload).encode()

    @property
    def is_success(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._payload


class FakeClient:
    calls = []
    response = FakeResponse()
    error = None

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def post(self, target, **kwargs):
        self.calls.append(("POST", target, kwargs))
        if self.error:
            raise self.error
        return self.response

    def get(self, target, **kwargs):
        self.calls.append(("GET", target, kwargs))
        if self.error:
            raise self.error
        return self.response


def _configure(monkeypatch, tmp_path, token="super-secret-token"):
    token_file = tmp_path / "nextcloud-token"
    token_file.write_text(token, encoding="utf-8")
    monkeypatch.setenv("NEXTCLOUD_8020_TOKEN_FILE", str(token_file))
    monkeypatch.setenv(
        "NEXTCLOUD_8020_BASE_URL",
        "http://agent_backend:23000/internal/nextcloud",
    )
    monkeypatch.setattr(client.httpx, "Client", FakeClient)
    FakeClient.calls.clear()
    FakeClient.response = FakeResponse()
    FakeClient.error = None
    return token


def test_missing_canonical_session_user_fails_before_http(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    result = json.loads(client.call("nc_file_find", {"path": "/8020"}))
    assert result["error"]["code"] == "nextcloud_actor_required"
    assert FakeClient.calls == []


def test_fixed_operation_uses_only_trusted_session_user(monkeypatch, tmp_path):
    token = _configure(monkeypatch, tmp_path)
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result = json.loads(client.call("nc_file_find", {"path": "/8020"}))
    finally:
        clear_session_vars(tokens)

    assert result["success"] is True
    assert len(FakeClient.calls) == 1
    verb, target, kwargs = FakeClient.calls[0]
    assert verb == "POST"
    assert target == "http://agent_backend:23000/internal/nextcloud/nc_file_find"
    assert kwargs["headers"]["x-hermes-actor-id"] == "nc:georg"
    assert kwargs["headers"]["authorization"] == f"Bearer {token}"
    assert kwargs["json"] == {"path": "/8020"}


def test_identity_and_transport_arguments_are_rejected(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    tokens = set_session_vars(user_id="nc:georg")
    try:
        for reserved in ("actor", "actor_id", "user_id", "url", "method", "header", "headers"):
            result = json.loads(client.call("nc_file_find", {reserved: "forged"}))
            assert result["error"]["code"] == "identity_or_transport_argument_rejected"
    finally:
        clear_session_vars(tokens)
    assert FakeClient.calls == []


def test_unknown_operation_never_reaches_http(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result = json.loads(client.call("nc_mail_send", {}))
    finally:
        clear_session_vars(tokens)
    assert result["error"]["code"] == "unsupported_operation"
    assert FakeClient.calls == []


def test_token_is_redacted_from_tool_result(monkeypatch, tmp_path):
    token = _configure(monkeypatch, tmp_path)
    FakeClient.response = FakeResponse(payload={"debug": f"unexpected {token}"})
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result_text = client.call("nc_file_find", {})
    finally:
        clear_session_vars(tokens)
    assert token not in result_text
    assert "[REDACTED]" in result_text


def test_network_error_does_not_expose_endpoint_or_secret(monkeypatch, tmp_path):
    token = _configure(monkeypatch, tmp_path)
    request = httpx.Request("POST", "http://agent_backend:23000/internal/nextcloud/nc_file_find")
    FakeClient.error = httpx.ConnectError(f"failed with {token}", request=request)
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result_text = client.call("nc_file_find", {})
    finally:
        clear_session_vars(tokens)
    assert token not in result_text
    assert "agent_backend" not in result_text
    assert json.loads(result_text)["error"]["code"] == "nextcloud_adapter_request_failed"


def test_noncanonical_user_and_invalid_base_fail_closed(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    tokens = set_session_vars(user_id="telegram:123")
    try:
        result = json.loads(client.call("nc_file_find", {}))
    finally:
        clear_session_vars(tokens)
    assert result["error"]["code"] == "nextcloud_actor_required"

    monkeypatch.setenv("NEXTCLOUD_8020_BASE_URL", "https://example.test/arbitrary")
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result = json.loads(client.call("nc_file_find", {}))
    finally:
        clear_session_vars(tokens)
    assert result["error"]["code"] == "nextcloud_adapter_unavailable"
    assert FakeClient.calls == []

    monkeypatch.setenv("NEXTCLOUD_8020_BASE_URL", "http://[malformed")
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result = json.loads(client.call("nc_file_find", {}))
    finally:
        clear_session_vars(tokens)
    assert result["error"]["code"] == "nextcloud_adapter_unavailable"
    assert FakeClient.calls == []


def test_http_failure_cannot_be_reported_as_success(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    FakeClient.response = FakeResponse(status_code=403, payload={"success": True, "error": "denied"})
    tokens = set_session_vars(user_id="nc:georg")
    try:
        result = json.loads(client.call("nc_file_find", {}))
    finally:
        clear_session_vars(tokens)
    assert result["success"] is False
    assert result["status"] == 403
