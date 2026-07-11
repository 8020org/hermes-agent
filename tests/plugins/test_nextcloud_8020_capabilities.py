from __future__ import annotations

import json

from plugins import nextcloud_8020
from plugins.nextcloud_8020 import client


class FakeResponse:
    status_code = 200
    is_success = True

    def __init__(self, capabilities):
        self.payload = {"capabilities": capabilities}
        self.content = json.dumps(self.payload).encode()

    def json(self):
        return self.payload


class FakeClient:
    capabilities = {}
    calls = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, target, **kwargs):
        self.calls.append((target, kwargs))
        return FakeResponse(self.capabilities)


def _configure(monkeypatch, tmp_path, capabilities):
    token_file = tmp_path / "token"
    token_file.write_text("secret", encoding="utf-8")
    monkeypatch.setenv("NEXTCLOUD_8020_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("NEXTCLOUD_8020_BASE_URL", raising=False)
    monkeypatch.setattr(client.httpx, "Client", FakeClient)
    FakeClient.capabilities = capabilities
    FakeClient.calls.clear()


def test_capability_checks_use_fixed_endpoint_and_exact_boolean(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path, {"files": True, "mail_read": False})
    assert client.files_available() is True
    assert client.mail_read_available() is False
    assert all(
        target == "http://agent_backend:23000/internal/nextcloud/capabilities"
        for target, _kwargs in FakeClient.calls
    )


def test_each_registered_tool_has_resource_appropriate_check(monkeypatch, tmp_path):
    _configure(
        monkeypatch,
        tmp_path,
        {
            "files": True,
            "mail_read": True,
            "mail_draft": False,
            "contacts": False,
            "calendar": False,
            "deck": False,
            "notifications": True,
        },
    )

    class Ctx:
        calls = []

        def register_tool(self, **kwargs):
            self.calls.append(kwargs)

    ctx = Ctx()
    nextcloud_8020.register(ctx)
    availability = {call["name"]: call["check_fn"]() for call in ctx.calls}
    assert availability == {
        "nc_file_find": True,
        "nc_file_read": True,
        "nc_file_write": True,
        "nc_mail_find": True,
        "nc_mail_get": True,
        "nc_mail_draft": False,
        "nc_contact_upsert": False,
        "nc_calendar_upsert": False,
        "nc_deck_card_upsert": False,
        "nc_notify": True,
    }


def test_missing_token_hides_every_capability(monkeypatch):
    monkeypatch.delenv("NEXTCLOUD_8020_TOKEN_FILE", raising=False)
    assert client.files_available() is False
    assert client.mail_read_available() is False
    assert client.mail_draft_available() is False
    assert client.contacts_available() is False
    assert client.calendar_available() is False
    assert client.deck_available() is False
    assert client.notifications_available() is False
