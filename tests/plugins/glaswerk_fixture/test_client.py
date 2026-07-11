from __future__ import annotations

import json

import httpx
import pytest

from plugins.glaswerk_fixture import client


@pytest.fixture(autouse=True)
def configured(monkeypatch, tmp_path):
    token = tmp_path / "token"
    token.write_text("provider-token-at-least-24-characters")
    monkeypatch.setenv("GLASWERK_FIXTURE_TOKEN_FILE", str(token))
    monkeypatch.setenv("GLASWERK_FIXTURE_BASE_URL", "http://fixture.test/v1")
    monkeypatch.setattr(client, "_session_actor", lambda: "nc:georg")
    monkeypatch.setattr(client.time, "sleep", lambda _: None)


class FakeClient:
    responses = []
    calls = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def response(status, payload, headers=None):
    return httpx.Response(status, json=payload, headers=headers or {}, request=httpx.Request("POST", "http://fixture.test"))


def price_args():
    return {
        "case_ref": "V-20260710-A7K3",
        "vehicle": {"make": "Volkswagen", "model": "Golf VII", "vin": "WVWZZZ1KZ6W000802"},
        "service": "Frontscheibentausch",
        "options": ["ADAS-Kalibrierung"],
        "effective_date": "2026-07-10",
        "idempotency_key": "case-anna-price-0001",
    }


def test_pricing_retries_exactly_once_with_identical_key(monkeypatch):
    FakeClient.calls = []
    FakeClient.responses = [
        response(503, {"success": False, "error": {"code": "warming_up"}}, {"Retry-After": "99"}),
        response(200, {"success": True, "lookup_id": "GWR-PRICE-1"}),
    ]
    sleeps = []
    monkeypatch.setattr(client.httpx, "Client", FakeClient)
    monkeypatch.setattr(client.time, "sleep", sleeps.append)
    result = json.loads(client.lookup_price(price_args()))
    assert result["success"] is True
    assert result["attempts"] == 2
    assert len(FakeClient.calls) == 2
    assert FakeClient.calls[0][2]["json"] == FakeClient.calls[1][2]["json"]
    assert FakeClient.calls[0][2]["json"]["idempotency_key"] == "case-anna-price-0001"
    assert sleeps == [2.0]


def test_second_retryable_failure_is_structured_and_stops(monkeypatch):
    FakeClient.calls = []
    FakeClient.responses = [
        response(429, {"success": False, "error": {"code": "busy", "retryable": True}}),
        response(503, {"success": False, "error": {"code": "down", "retryable": True}}),
    ]
    monkeypatch.setattr(client.httpx, "Client", FakeClient)
    result = json.loads(client.lookup_price(price_args()))
    assert result["success"] is False
    assert result["attempts"] == 2
    assert result["status"] == 503
    assert len(FakeClient.calls) == 2


def test_timeout_retries_once_but_nonretryable_400_does_not(monkeypatch):
    FakeClient.calls = []
    request = httpx.Request("POST", "http://fixture.test")
    FakeClient.responses = [httpx.ReadTimeout("slow", request=request), response(200, {"success": True})]
    monkeypatch.setattr(client.httpx, "Client", FakeClient)
    assert json.loads(client.lookup_price(price_args()))["attempts"] == 2
    assert len(FakeClient.calls) == 2

    FakeClient.calls = []
    FakeClient.responses = [response(400, {"success": False, "error": {"code": "invalid", "retryable": False}})]
    result = json.loads(client.lookup_price(price_args()))
    assert result["attempts"] == 1
    assert result["status"] == 400
    assert len(FakeClient.calls) == 1


def test_actor_and_token_are_server_side(monkeypatch):
    monkeypatch.setattr(client, "_session_actor", lambda: "")
    result = json.loads(client.list_accounts())
    assert result["error"]["code"] == "fixture_context_required"
    assert result["attempts"] == 0
