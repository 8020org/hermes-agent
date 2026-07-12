from __future__ import annotations

import importlib
import json
from pathlib import Path
import subprocess

import pytest
import yaml
from gateway.session_context import reset_session_vars, set_session_vars


documents = importlib.import_module("plugins.8020_documents")
renderer = importlib.import_module("plugins.8020_documents.renderer")
extractor = importlib.import_module("plugins.8020_documents.invoice_extractor")
schemas = importlib.import_module("plugins.8020_documents.schemas")


def valid_offer() -> dict:
    return {
        "case_id": "V-20260710-A7K3",
        "customer": {
            "name": "Anna Becker",
            "email": "anna.becker@example.test",
            "phone": "+49 221 5550102",
            "street": "Kundinnenweg 8",
            "postal_code": "50667",
            "city": "Köln",
        },
        "vehicle": {
            "make": "Volkswagen",
            "model": "Golf VIII",
            "registration_plate": "K-AB 8020",
            "vin": "WVWZZZCDZPW123456",
        },
        "insurer": {"name": "Rheinland Versicherung AG", "claim_number": "S-2026-8020"},
        "issue_date": "2026-07-10",
        "effective_date": "2026-07-10",
        "valid_until": "2026-07-31",
        "line_items": [
            {"description": "Frontscheibe mit Sensorhalter", "quantity": "1", "unit": "Stück", "unit_net": "620.00", "net": "620.00"},
            {"description": "Aus- und Einbau", "quantity": "2.5", "unit": "Stunde", "unit_net": "88.00", "net": "220.00"},
            {"description": "ADAS-Kalibrierung", "quantity": "1", "unit": "Pauschale", "unit_net": "160.00", "net": "160.00"},
        ],
        "totals": {"net": "1000.00", "vat_rate": "19.00", "vat": "190.00", "gross": "1190.00", "currency": "EUR"},
        "terms": ["Preisbindung bis zum angegebenen Gültigkeitsdatum.", "Termin nach gemeinsamer Abstimmung."],
    }


class FakeContext:
    def __init__(self):
        self.calls = []

    def register_tool(self, **kwargs):
        self.calls.append(kwargs)


def _walk_objects(schema: dict):
    if schema.get("type") == "object":
        yield schema
        for child in schema.get("properties", {}).values():
            yield from _walk_objects(child)
    elif schema.get("type") == "array":
        yield from _walk_objects(schema["items"])


def test_manifest_and_registration_separate_render_and_read_only_extraction():
    manifest = yaml.safe_load(Path(documents.__file__).with_name("plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["kind"] == "standalone"
    assert manifest["provides_tools"] == ["render_offer_pdf", "extract_invoice_document"]
    ctx = FakeContext()
    documents.register(ctx)
    assert len(ctx.calls) == 2
    by_name = {call["name"]: call for call in ctx.calls}
    assert by_name["render_offer_pdf"]["toolset"] == "8020_documents"
    assert by_name["render_offer_pdf"]["check_fn"] is renderer.renderer_available
    assert by_name["extract_invoice_document"]["toolset"] == "8020_invoice_documents"
    assert by_name["extract_invoice_document"]["check_fn"] is extractor.extractor_available


def test_schema_is_closed_at_every_object_and_has_no_dangerous_argument_ceiling():
    parameters = schemas.RENDER_OFFER_PDF["parameters"]
    assert all(node["additionalProperties"] is False for node in _walk_objects(parameters))
    serialized = json.dumps(parameters, ensure_ascii=False, sort_keys=True).lower()
    for forbidden in ("html", "css", "remote", "resource", "shell", "actor", "url", "header"):
        assert f'"{forbidden}"' not in serialized
    property_names = set()
    for node in _walk_objects(parameters):
        property_names.update(node.get("properties", {}))
    assert property_names.isdisjoint(
        {"html", "css", "remote", "resource", "path", "shell", "actor", "url", "header", "headers"}
    )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda offer: offer["totals"].update(net="999.99"), "Positionssumme"),
        (lambda offer: offer["totals"].update(vat="189.99"), "Umsatzsteuersatz"),
        (lambda offer: offer["totals"].update(gross="1189.99"), r"Netto \+ Umsatzsteuer"),
        (lambda offer: offer["line_items"][0].update(net="619.99"), "Menge × Einzelpreis"),
        (lambda offer: offer["totals"].update(currency="USD"), "EUR"),
        (lambda offer: offer.update(case_id="V-20260710-../../etc"), "case_id"),
        (lambda offer: offer.update(output_path="/tmp/evil.pdf"), "ungültige Felder"),
        (lambda offer: offer.update(issue_date="2025-07-10"), "Jahr der case_id"),
    ],
)
def test_validation_rejects_bad_totals_traversal_and_forbidden_fields(mutation, message):
    offer = valid_offer()
    mutation(offer)
    with pytest.raises(renderer.OfferValidationError, match=message):
        renderer.validate_offer(offer)


def test_decimal_validation_rejects_float_exponent_nan_and_excess_precision():
    for value in (1000.0, "1e3", "NaN", "1000.000"):
        offer = valid_offer()
        offer["totals"]["net"] = value
        with pytest.raises(renderer.OfferValidationError):
            renderer.validate_offer(offer)


def test_customer_address_is_optional_but_never_partial():
    without_address = valid_offer()
    for key in ("street", "postal_code", "city"):
        without_address["customer"].pop(key)
    normalized = renderer.validate_offer(without_address)
    assert set(normalized["customer"]) == {"name", "email", "phone"}

    partial = valid_offer()
    partial["customer"].pop("city")
    with pytest.raises(renderer.OfferValidationError, match="vollständig"):
        renderer.validate_offer(partial)


def _nextcloud_write_result(arguments: dict, status: str = "created") -> str:
    return json.dumps({
        "success": True,
        "result": {
            "status": status,
            "file": {
                "file_id": "8020",
                "path": arguments["path"].removeprefix("/"),
                "link": "/index.php/f/8020",
                "sha256": arguments["sha256"],
            },
        },
    })


def test_actor_is_only_read_from_trusted_session_environment(monkeypatch):
    monkeypatch.setattr(renderer, "_render_bytes", lambda _offer: b"%PDF-1.7\nfixture\n%%EOF\n")
    monkeypatch.setattr(renderer, "_nextcloud_call", lambda _operation, args: _nextcloud_write_result(args))
    try:
        set_session_vars(user_id="")
        with pytest.raises(PermissionError):
            renderer.render_offer(valid_offer())
        set_session_vars(user_id="nc:admin")
        with pytest.raises(PermissionError):
            renderer.render_offer(valid_offer())
        monkeypatch.setenv("HERMES_SESSION_USER_ID", "nc:admin")
        set_session_vars(user_id="nc:georg")
        assert renderer.render_offer(valid_offer())["status"] == "created"
        injected = valid_offer()
        injected["actor"] = "nc:georg"
        with pytest.raises(renderer.OfferValidationError):
            renderer.render_offer(injected)
    finally:
        reset_session_vars()


def test_validation_and_render_failure_never_calls_nextcloud(monkeypatch):
    calls = []
    monkeypatch.setattr(renderer, "_nextcloud_call", lambda *args: calls.append(args))
    try:
        set_session_vars(user_id="nc:georg")
        bad = valid_offer()
        bad["totals"]["gross"] = "1.00"
        with pytest.raises(renderer.OfferValidationError):
            renderer.render_offer(bad)
        assert calls == []

        monkeypatch.setattr(renderer, "_render_bytes", lambda _offer: (_ for _ in ()).throw(RuntimeError("boom")))
        with pytest.raises(RuntimeError, match="boom"):
            renderer.render_offer(valid_offer())
        assert calls == []
    finally:
        reset_session_vars()


def test_replay_and_changed_semantics_use_one_canonical_nextcloud_path(monkeypatch):
    monkeypatch.setattr(
        renderer,
        "_render_bytes",
        lambda offer: b"%PDF-1.7\n" + json.dumps(offer, sort_keys=True).encode() + b"\n%%EOF\n",
    )
    persisted: dict[str, str] = {}

    def write(_operation, arguments):
        previous = persisted.get(arguments["path"])
        status = "unchanged" if previous == arguments["sha256"] else ("updated" if previous else "created")
        persisted[arguments["path"]] = arguments["sha256"]
        return _nextcloud_write_result(arguments, status)

    monkeypatch.setattr(renderer, "_nextcloud_call", write)
    try:
        set_session_vars(user_id="nc:georg")
        first = renderer.render_offer(valid_offer())
        replay = renderer.render_offer(valid_offer())
        assert first["status"] == "created"
        assert replay["status"] == "unchanged"
        assert first["sha256"] == replay["sha256"]

        changed = valid_offer()
        changed["terms"][1] = "Termin nach schriftlicher Abstimmung."
        update = renderer.render_offer(changed)
        assert update["status"] == "updated"
        assert update["sha256"] != first["sha256"]
        assert len(persisted) == 1
        assert update["path"] == "/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente/Angebot-V-20260710-A7K3.pdf"
        assert update["file_id"] == "8020"
        assert update["link"] == "/index.php/f/8020"
        assert "nc_file_find" in update["next_step"]
    finally:
        reset_session_vars()


def test_external_and_filesystem_resource_fetch_is_denied():
    for address in ("https://example.invalid/logo.svg", "file:///etc/passwd", "/etc/passwd"):
        with pytest.raises(ValueError, match="disabled"):
            renderer._deny_external_fetch(address)


def test_offer_template_context_loads_only_bundled_logo():
    context = renderer._template_context(renderer.validate_offer(valid_offer()))
    assert context["logo_data_uri"].startswith("data:image/svg+xml;base64,")


def test_scan_extraction_exposes_private_page_images_for_native_vision(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "scan.pdf"
    source.write_bytes(b"%PDF-1.4\nfixture scan\n%%EOF\n")
    monkeypatch.setattr(extractor, "WORKSPACE_ROOTS", {"nc:georg": workspace})
    monkeypatch.setattr(extractor, "_pdf_pages", lambda _source: 1)
    preview = tmp_path / "cache" / "page-1.png"

    def fake_run(arguments, timeout=45):
        if arguments[0].endswith("pdftotext"):
            output = b""
        elif arguments[0].endswith("pdftoppm"):
            prefix = Path(arguments[-1])
            prefix.with_suffix(".pgm").write_bytes(b"P5\n1 1\n255\n\x00")
            output = b""
        elif arguments[0].endswith("tesseract"):
            output = b"Rechnung: ER-2026-0017\nGesamt: 655,69 EUR\n"
        else:  # pragma: no cover - guards future extractor command changes
            raise AssertionError(arguments)
        return subprocess.CompletedProcess(arguments, 0, stdout=output, stderr=b"")

    def fake_previews(_source, pages, _digest):
        assert pages == 1
        preview.parent.mkdir()
        preview.write_bytes(b"\x89PNG\r\n\x1a\n")
        return [str(preview)]

    monkeypatch.setattr(extractor, "_run", fake_run)
    monkeypatch.setattr(extractor, "_render_page_images", fake_previews)
    result = extractor.extract_invoice("/scan.pdf", actor="nc:georg")
    assert result["method"] == "pdf_ocr"
    assert result["page_images"] == [str(preview)]
    assert "ER-2026-0017" in result["text"]


def test_text_pdf_and_xml_do_not_create_vision_previews(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    pdf = workspace / "invoice.pdf"
    pdf.write_bytes(b"%PDF-1.4\nfixture\n%%EOF\n")
    xml = workspace / "invoice.xml"
    xml.write_text("<Invoice>" + "x" * 100 + "</Invoice>", encoding="utf-8")
    monkeypatch.setattr(extractor, "WORKSPACE_ROOTS", {"nc:georg": workspace})
    monkeypatch.setattr(extractor, "_pdf_pages", lambda _source: 1)
    monkeypatch.setattr(
        extractor,
        "_run",
        lambda arguments, timeout=45: subprocess.CompletedProcess(
            arguments, 0, stdout=(b"born digital invoice " * 10), stderr=b""
        ),
    )
    monkeypatch.setattr(
        extractor,
        "_render_page_images",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not render")),
    )
    assert extractor.extract_invoice("/invoice.pdf", actor="nc:georg")["page_images"] == []
    assert extractor.extract_invoice("/invoice.xml", actor="nc:georg")["page_images"] == []
