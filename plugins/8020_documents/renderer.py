"""Validate and deterministically render one canonical Glaswerk offer PDF."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from jinja2 import Environment, StrictUndefined, select_autoescape
from .template import HTML_TEMPLATE, TEMPLATE_VERSION

ALLOWED_ACTORS = frozenset({"nc:georg"})
_CASE_RE = re.compile(r"^V-(?P<year>[0-9]{4})[0-9]{4}-[A-Z0-9]{4,12}$")
_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_POSTAL_RE = re.compile(r"^[0-9]{5}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_MONEY_RE = re.compile(r"^(0|[1-9][0-9]{0,7})\.[0-9]{2}$")
_RATE_RE = re.compile(r"^(0|[1-9][0-9]?)\.[0-9]{2}$")
_QUANTITY_RE = re.compile(r"^(0|[1-9][0-9]{0,5})(\.[0-9]{1,3})?$")
_ALLOWED_UNITS = {"Stück", "Pauschale", "Stunde"}
_TOP_KEYS = {
    "case_id", "customer", "vehicle", "insurer", "issue_date", "effective_date",
    "valid_until", "line_items", "totals", "terms",
}
_CUSTOMER_KEYS = {"name", "email", "phone", "street", "postal_code", "city"}
_VEHICLE_KEYS = {"make", "model", "registration_plate", "vin"}
_INSURER_KEYS = {"name", "claim_number"}
_ITEM_KEYS = {"description", "quantity", "unit", "unit_net", "net"}
_TOTAL_KEYS = {"net", "vat_rate", "vat", "gross", "currency"}
_CENT = Decimal("0.01")


def _nextcloud_call(operation: str, arguments: dict[str, Any]) -> str:
    """Resolve the winning user plugin lazily after Hermes discovery."""
    try:
        from hermes_plugins.nextcloud_8020.client import call
    except ImportError:  # bundled module and focused unit-test fallback
        from plugins.nextcloud_8020.client import call
    return call(operation, arguments)


class OfferValidationError(ValueError):
    """Raised before rendering when semantic offer data is invalid."""


def renderer_available() -> bool:
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


def _exact_object(
    value: Any,
    keys: set[str],
    label: str,
    required: set[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OfferValidationError(f"{label} muss ein Objekt sein")
    unknown = set(value) - keys
    missing = (required if required is not None else keys) - set(value)
    if unknown or missing:
        raise OfferValidationError(f"{label} hat ungültige Felder (fehlt={sorted(missing)}, unbekannt={sorted(unknown)})")
    return value


def _text(value: Any, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise OfferValidationError(f"{label} muss nichtleerer Text mit höchstens {maximum} Zeichen sein")
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise OfferValidationError(f"{label} enthält unzulässige Steuerzeichen")
    return value.strip()


def _decimal(value: Any, pattern: re.Pattern[str], label: str) -> Decimal:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise OfferValidationError(f"{label} hat kein gültiges Dezimalformat")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise OfferValidationError(f"{label} ist keine gültige Dezimalzahl") from exc
    if not parsed.is_finite():
        raise OfferValidationError(f"{label} muss endlich sein")
    return parsed


def _date(value: Any, label: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise OfferValidationError(f"{label} muss ein ISO-Datum sein")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise OfferValidationError(f"{label} ist kein gültiges Datum") from exc


def validate_offer(raw: Any) -> dict[str, Any]:
    """Return an exact, normalized copy or fail before any filesystem write."""
    offer = deepcopy(_exact_object(raw, _TOP_KEYS, "Angebot"))
    match = _CASE_RE.fullmatch(_text(offer["case_id"], "case_id", 32))
    if match is None:
        raise OfferValidationError("case_id hat nicht das erwartete kanonische Format")

    customer = _exact_object(
        offer["customer"], _CUSTOMER_KEYS, "customer", {"name", "email", "phone"}
    )
    address_keys = {"street", "postal_code", "city"}
    supplied_address_keys = address_keys & set(customer)
    if supplied_address_keys and supplied_address_keys != address_keys:
        raise OfferValidationError("customer-Anschrift muss vollständig sein oder entfallen")
    for key, maximum in (("name", 160), ("email", 254), ("phone", 60)):
        customer[key] = _text(customer[key], f"customer.{key}", maximum)
    if supplied_address_keys:
        customer["street"] = _text(customer["street"], "customer.street", 160)
        customer["city"] = _text(customer["city"], "customer.city", 160)
        customer["postal_code"] = _text(customer["postal_code"], "customer.postal_code", 5)
        if not _POSTAL_RE.fullmatch(customer["postal_code"]):
            raise OfferValidationError("customer.postal_code muss fünfstellig sein")
    if not _EMAIL_RE.fullmatch(customer["email"]):
        raise OfferValidationError("customer.email ist ungültig")

    vehicle = _exact_object(offer["vehicle"], _VEHICLE_KEYS, "vehicle")
    for key, maximum in (("make", 160), ("model", 160), ("registration_plate", 20)):
        vehicle[key] = _text(vehicle[key], f"vehicle.{key}", maximum)
    vehicle["vin"] = _text(vehicle["vin"], "vehicle.vin", 17).upper()
    if not _VIN_RE.fullmatch(vehicle["vin"]):
        raise OfferValidationError("vehicle.vin ist keine gültige 17-stellige FIN")

    insurer = _exact_object(offer["insurer"], _INSURER_KEYS, "insurer")
    insurer["name"] = _text(insurer["name"], "insurer.name", 160)
    insurer["claim_number"] = _text(insurer["claim_number"], "insurer.claim_number", 80)

    issued = _date(offer["issue_date"], "issue_date")
    effective = _date(offer["effective_date"], "effective_date")
    valid_until = _date(offer["valid_until"], "valid_until")
    if not issued <= effective <= valid_until:
        raise OfferValidationError("Datumsreihenfolge muss issue_date <= effective_date <= valid_until sein")
    if issued.year != int(match.group("year")):
        raise OfferValidationError("issue_date und das Jahr der case_id müssen übereinstimmen")

    items = offer["line_items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        raise OfferValidationError("line_items muss 1 bis 20 Positionen enthalten")
    computed_net = Decimal("0.00")
    for index, item_value in enumerate(items):
        item = _exact_object(item_value, _ITEM_KEYS, f"line_items[{index}]")
        item["description"] = _text(item["description"], f"line_items[{index}].description", 240)
        item["unit"] = _text(item["unit"], f"line_items[{index}].unit", 20)
        if item["unit"] not in _ALLOWED_UNITS:
            raise OfferValidationError(f"line_items[{index}].unit ist nicht erlaubt")
        quantity = _decimal(item["quantity"], _QUANTITY_RE, f"line_items[{index}].quantity")
        unit_net = _decimal(item["unit_net"], _MONEY_RE, f"line_items[{index}].unit_net")
        item_net = _decimal(item["net"], _MONEY_RE, f"line_items[{index}].net")
        if quantity <= 0:
            raise OfferValidationError(f"line_items[{index}].quantity muss größer null sein")
        expected_item_net = (quantity * unit_net).quantize(_CENT, rounding=ROUND_HALF_UP)
        if item_net != expected_item_net:
            raise OfferValidationError(f"line_items[{index}].net stimmt nicht mit Menge × Einzelpreis überein")
        computed_net += item_net

    totals = _exact_object(offer["totals"], _TOTAL_KEYS, "totals")
    if totals["currency"] != "EUR":
        raise OfferValidationError("totals.currency muss EUR sein")
    declared_net = _decimal(totals["net"], _MONEY_RE, "totals.net")
    vat_rate = _decimal(totals["vat_rate"], _RATE_RE, "totals.vat_rate")
    declared_vat = _decimal(totals["vat"], _MONEY_RE, "totals.vat")
    declared_gross = _decimal(totals["gross"], _MONEY_RE, "totals.gross")
    computed_net = computed_net.quantize(_CENT)
    expected_vat = (computed_net * vat_rate / Decimal("100")).quantize(_CENT, rounding=ROUND_HALF_UP)
    if declared_net != computed_net:
        raise OfferValidationError("totals.net stimmt nicht mit der Positionssumme überein")
    if declared_vat != expected_vat:
        raise OfferValidationError("totals.vat stimmt nicht mit Nettosumme × Umsatzsteuersatz überein")
    if declared_gross != declared_net + declared_vat:
        raise OfferValidationError("totals.gross stimmt nicht mit Netto + Umsatzsteuer überein")

    terms = offer["terms"]
    if not isinstance(terms, list) or not 1 <= len(terms) <= 8:
        raise OfferValidationError("terms muss 1 bis 8 Einträge enthalten")
    offer["terms"] = [_text(term, f"terms[{index}]", 500) for index, term in enumerate(terms)]
    return offer


def _de_date(value: str) -> str:
    parsed = date.fromisoformat(value)
    return f"{parsed.day:02d}.{parsed.month:02d}.{parsed.year:04d}"


def _de_decimal(value: str) -> str:
    whole, fraction = value.split(".", 1)
    return f"{int(whole):,}".replace(",", ".") + "," + fraction


def _template_context(offer: dict[str, Any]) -> dict[str, Any]:
    context = deepcopy(offer)
    logo = Path(__file__).with_name("assets").joinpath("glaswerk-rhein.svg").read_bytes()
    context["logo_data_uri"] = "data:image/svg+xml;base64," + base64.b64encode(logo).decode("ascii")
    context["offer_number"] = "A-" + offer["case_id"].removeprefix("V-")
    context["issue_date_de"] = _de_date(offer["issue_date"])
    context["effective_date_de"] = _de_date(offer["effective_date"])
    context["valid_until_de"] = _de_date(offer["valid_until"])
    context["template_version"] = TEMPLATE_VERSION
    for item in context["line_items"]:
        item["quantity_de"] = item["quantity"].replace(".", ",")
        item["unit_net_de"] = _de_decimal(item["unit_net"])
        item["net_de"] = _de_decimal(item["net"])
    for key in ("net", "vat_rate", "vat", "gross"):
        context["totals"][f"{key}_de"] = _de_decimal(context["totals"][key])
    return context


def _deny_external_fetch(url: str, timeout: int = 10, ssl_context: Any = None) -> Any:
    del timeout, ssl_context
    prefix = "data:image/svg+xml;base64,"
    if url.startswith(prefix):
        try:
            content = base64.b64decode(url.removeprefix(prefix), validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("invalid embedded renderer asset") from exc
        from weasyprint.urls import URLFetcherResponse

        return URLFetcherResponse(url, content, headers={"Content-Type": "image/svg+xml"})
    raise ValueError("external and filesystem resources are disabled")


def _render_bytes(offer: dict[str, Any]) -> bytes:
    try:
        from weasyprint import HTML
    except (ImportError, OSError) as exc:
        raise RuntimeError("WeasyPrint ist für render_offer_pdf nicht installiert") from exc
    environment = Environment(
        autoescape=select_autoescape(default=True, default_for_string=True),
        undefined=StrictUndefined,
    )
    html = environment.from_string(HTML_TEMPLATE).render(**_template_context(offer))
    # A fixed identifier removes the only caller-controlled PDF identity seam.
    semantic_hash = hashlib.sha256(
        json.dumps(offer, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).digest()[:16]
    pdf = HTML(string=html, url_fetcher=_deny_external_fetch).write_pdf(
        pdf_identifier=semantic_hash,
        full_fonts=True,
        presentational_hints=False,
    )
    if not pdf.startswith(b"%PDF-") or b"%%EOF" not in pdf[-1024:]:
        raise RuntimeError("WeasyPrint lieferte kein strukturell gültiges PDF")
    return pdf


def _actor() -> str:
    try:
        from gateway.session_context import get_session_env

        actor = str(get_session_env("HERMES_SESSION_USER_ID") or "").strip()
    except Exception:
        actor = ""
    if actor not in ALLOWED_ACTORS:
        raise PermissionError("render_offer_pdf ist nur für die konfigurierte Nextcloud-Sitzung verfügbar")
    return actor


def _target_path(offer: dict[str, Any]) -> str:
    match = _CASE_RE.fullmatch(offer["case_id"])
    assert match is not None
    return (
        f"/8020/Vorgänge/{match.group('year')}/{offer['case_id']}/Dokumente/"
        f"Angebot-{offer['case_id']}.pdf"
    )


def render_offer(raw: Any) -> dict[str, str]:
    """Validate, render in memory, and atomically materialize the canonical file."""
    offer = validate_offer(raw)
    _actor()
    target = _target_path(offer)
    pdf = _render_bytes(offer)
    digest = hashlib.sha256(pdf).hexdigest()
    raw = _nextcloud_call(
        "nc_offer_pdf_write",
        {
            "path": target,
            "content_base64": base64.b64encode(pdf).decode("ascii"),
            "sha256": digest,
        },
    )
    try:
        response = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Nextcloud lieferte keine gültige PDF-Schreibbestätigung") from exc
    result = response.get("result") if isinstance(response, dict) else None
    file_result = result.get("file") if isinstance(result, dict) else None
    if (
        response.get("success") is not True
        or not isinstance(file_result, dict)
        or str(file_result.get("path", "")).removeprefix("/") != target.removeprefix("/")
        or file_result.get("sha256") != digest
        or result.get("status") not in {"created", "updated", "unchanged"}
    ):
        raise RuntimeError("Nextcloud konnte das Angebot-PDF nicht actor-gebunden bestätigen")
    return {
        "status": result["status"],
        "path": target,
        "sha256": digest,
        "file_id": str(file_result["file_id"]),
        "link": str(file_result["link"]),
        "template_version": TEMPLATE_VERSION,
        "next_step": "nc_file_find mit diesem path aufrufen, um die native Nextcloud-Datei erneut zu bestätigen.",
    }
