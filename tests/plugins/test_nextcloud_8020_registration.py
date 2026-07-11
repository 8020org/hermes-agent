from __future__ import annotations

import json
from pathlib import Path

import yaml

from plugins import nextcloud_8020


EXPECTED_TOOLS = {
    "nc_file_find",
    "nc_file_read",
    "nc_file_write",
    "nc_file_move",
    "nc_mail_find",
    "nc_mail_get",
    "nc_mail_attachment_save",
    "nc_mail_draft",
    "nc_contact_upsert",
    "nc_calendar_upsert",
    "nc_deck_card_upsert",
    "nc_notify",
}


class FakeContext:
    def __init__(self):
        self.calls = []

    def register_tool(self, **kwargs):
        self.calls.append(kwargs)


def test_manifest_and_registration_expose_exact_closed_surface():
    manifest_path = Path(nextcloud_8020.__file__).with_name("plugin.yaml")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    assert manifest["kind"] == "standalone"
    assert set(manifest["provides_tools"]) == EXPECTED_TOOLS
    assert len(manifest["provides_tools"]) == 12

    ctx = FakeContext()
    nextcloud_8020.register(ctx)
    assert {call["name"] for call in ctx.calls} == EXPECTED_TOOLS
    assert len(ctx.calls) == 12
    by_name = {call["name"]: call["toolset"] for call in ctx.calls}
    assert {by_name[name] for name in ("nc_file_find", "nc_file_read", "nc_file_write", "nc_file_move")} == {
        "nextcloud_8020_files"
    }
    assert {by_name[name] for name in ("nc_mail_find", "nc_mail_get", "nc_mail_attachment_save", "nc_mail_draft")} == {
        "nextcloud_8020_mail"
    }
    assert by_name["nc_contact_upsert"] == "nextcloud_8020_contacts"
    assert by_name["nc_calendar_upsert"] == "nextcloud_8020_calendar"
    assert by_name["nc_deck_card_upsert"] == "nextcloud_8020_deck"
    assert by_name["nc_notify"] == "nextcloud_8020_notifications"
    assert all(call["check_fn"] is not None for call in ctx.calls)


def test_model_schemas_contain_no_identity_or_transport_selector():
    ctx = FakeContext()
    nextcloud_8020.register(ctx)

    forbidden = ("actor", "url", "method", "header")
    for call in ctx.calls:
        schema_text = json.dumps(call["schema"], sort_keys=True).lower()
        assert all(word not in schema_text for word in forbidden), call["name"]
        assert call["schema"]["parameters"]["additionalProperties"] is False


def test_forbidden_consequential_tools_do_not_exist():
    ctx = FakeContext()
    nextcloud_8020.register(ctx)
    names = {call["name"] for call in ctx.calls}
    assert not any(
        fragment in name
        for name in names
        for fragment in ("send", "share", "delete", "invite", "admin", "approve", "memory", "workflow")
    )
