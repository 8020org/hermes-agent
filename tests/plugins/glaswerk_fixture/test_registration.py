from __future__ import annotations

import json
from pathlib import Path

import yaml

from plugins import glaswerk_fixture


EXPECTED = {"bank_list_accounts", "bank_list_transactions", "lookup_price"}


class Context:
    def __init__(self):
        self.calls = []

    def register_tool(self, **kwargs):
        self.calls.append(kwargs)


def test_exact_closed_tool_surface_has_no_control_or_transport_inputs():
    manifest = yaml.safe_load(Path(glaswerk_fixture.__file__).with_name("plugin.yaml").read_text())
    assert set(manifest["provides_tools"]) == EXPECTED
    context = Context()
    glaswerk_fixture.register(context)
    assert {call["name"] for call in context.calls} == EXPECTED
    by_name = {call["name"]: call["toolset"] for call in context.calls}
    assert by_name["bank_list_accounts"] == "glaswerk_fixture_bank"
    assert by_name["bank_list_transactions"] == "glaswerk_fixture_bank"
    assert by_name["lookup_price"] == "glaswerk_fixture_pricing"
    assert all(call["schema"]["parameters"]["additionalProperties"] is False for call in context.calls)
    rendered = json.dumps([call["schema"] for call in context.calls]).lower()
    for forbidden in ("actor", "user_id", "url", "header", "method", "reset", "advance", "fault", "operator"):
        assert forbidden not in rendered


def test_nested_vehicle_schema_is_closed():
    context = Context()
    glaswerk_fixture.register(context)
    lookup = next(call for call in context.calls if call["name"] == "lookup_price")
    assert lookup["schema"]["parameters"]["properties"]["vehicle"]["additionalProperties"] is False
