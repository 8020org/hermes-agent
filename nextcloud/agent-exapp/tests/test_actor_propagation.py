from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from starlette.requests import Request


EXAPP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EXAPP_ROOT))

from ex_app.lib import main  # noqa: E402


def make_request(
    *,
    username: str | None = "georg",
    body: dict | None = None,
    query: str = "",
    headers: dict[str, str] | None = None,
    method: str = "POST",
) -> Request:
    raw_body = json.dumps(body or {}).encode()
    request_headers = {
        "host": "georghans.de",
        "content-type": "application/json",
        **(headers or {}),
    }
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": "/api/sessions",
        "raw_path": b"/api/sessions",
        "query_string": query.encode(),
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in request_headers.items()
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("georghans.de", 443),
    }
    if username is not None:
        scope["username"] = username

    delivered = False

    async def receive():
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": raw_body, "more_body": False}

    return Request(scope, receive)


class FakeAsyncClient:
    calls: list[dict] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def request(self, method, url, *, headers, content=None):
        self.calls.append(
            {"method": method, "url": url, "headers": headers, "content": content}
        )
        request = httpx.Request(method, url)
        return httpx.Response(200, json={"ok": True}, request=request)


class ActorPropagationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeAsyncClient.calls.clear()

    async def test_verified_scope_uid_overwrites_client_actor_choices(self):
        request = make_request(
            username="georg",
            query="limit=5&actor_id=nc%3Amallory&user_id=mallory",
            headers={
                "x-nextcloud-user-id": "mallory",
                "x-hermes-actor-id": "nc:mallory",
                "x-request-id": "request-123",
            },
            body={
                "title": "Meine Sitzung",
                "actor_id": "nc:mallory",
                "user_id": "mallory",
            },
        )

        with (
            patch.object(main, "BRIDGE_URL", "http://agent-bridge:8026"),
            patch.object(main, "_bridge_internal_token", return_value="bridge-secret"),
            patch.object(main.httpx, "AsyncClient", FakeAsyncClient),
        ):
            response = await main._proxy_bridge_api("sessions", request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(FakeAsyncClient.calls), 1)
        call = FakeAsyncClient.calls[0]
        self.assertEqual(call["headers"]["x-nextcloud-user-id"], "georg")
        self.assertEqual(call["headers"]["authorization"], "Bearer bridge-secret")
        self.assertEqual(call["headers"]["x-request-id"], "request-123")
        self.assertNotIn("x-hermes-actor-id", call["headers"])
        self.assertEqual(call["url"], "http://agent-bridge:8026/api/sessions?limit=5")
        self.assertEqual(json.loads(call["content"]), {"title": "Meine Sitzung"})

    async def test_missing_or_invalid_verified_scope_uid_fails_before_bridge(self):
        for username in (None, "", "nc:georg", "georg\r\nforged"):
            with self.subTest(username=username):
                request = make_request(
                    username=username,
                    headers={"x-nextcloud-user-id": "georg"},
                )
                with patch.object(main.httpx, "AsyncClient", FakeAsyncClient):
                    response = await main._proxy_bridge_api("sessions", request)
                self.assertEqual(response.status_code, 401)
        self.assertEqual(FakeAsyncClient.calls, [])

    def test_non_json_body_is_not_rewritten(self):
        body = b"actor_id=nc%3Amallory&message=hello"
        self.assertIs(main._strip_untrusted_actor_fields(body, "text/plain"), body)

    async def test_edge_method_marker_restores_only_post_to_patch(self):
        request = make_request(
            headers={main.ORIGINAL_METHOD_HEADER: "PATCH"},
            body={"title": "Neu"},
        )
        with (
            patch.object(main, "BRIDGE_URL", "http://agent-bridge:8026"),
            patch.object(main, "_bridge_internal_token", return_value="bridge-secret"),
            patch.object(main.httpx, "AsyncClient", FakeAsyncClient),
        ):
            response = await main._proxy_bridge_api("sessions/owned", request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(FakeAsyncClient.calls[0]["method"], "PATCH")

        forged = make_request(
            method="PUT",
            headers={main.ORIGINAL_METHOD_HEADER: "PATCH"},
        )
        self.assertEqual(main._effective_request_method(forged), "PUT")


if __name__ == "__main__":
    unittest.main()
