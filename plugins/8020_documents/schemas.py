"""Closed model-facing schema for the Glaswerk offer renderer."""

from __future__ import annotations


def _object(properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_SHORT_TEXT = {"type": "string", "minLength": 1, "maxLength": 160}
_MONEY = {"type": "string", "pattern": r"^(0|[1-9][0-9]{0,7})\.[0-9]{2}$"}
_QUANTITY = {"type": "string", "pattern": r"^(0|[1-9][0-9]{0,5})(\.[0-9]{1,3})?$"}
_DATE = {"type": "string", "format": "date", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}

_CUSTOMER = _object(
    {
        "name": _SHORT_TEXT,
        "email": {"type": "string", "minLength": 3, "maxLength": 254},
        "phone": {"type": "string", "minLength": 3, "maxLength": 60},
        "street": _SHORT_TEXT,
        "postal_code": {"type": "string", "pattern": r"^[0-9]{5}$"},
        "city": _SHORT_TEXT,
    },
    ["name", "email", "phone"],
)

_VEHICLE = _object(
    {
        "make": _SHORT_TEXT,
        "model": _SHORT_TEXT,
        "registration_plate": {"type": "string", "minLength": 1, "maxLength": 20},
        "vin": {"type": "string", "pattern": r"^[A-HJ-NPR-Z0-9]{17}$"},
    },
    ["make", "model", "registration_plate", "vin"],
)

_INSURER = _object(
    {
        "name": _SHORT_TEXT,
        "claim_number": {"type": "string", "minLength": 1, "maxLength": 80},
    },
    ["name", "claim_number"],
)

_LINE_ITEM = _object(
    {
        "description": {"type": "string", "minLength": 1, "maxLength": 240},
        "quantity": _QUANTITY,
        "unit": {"type": "string", "enum": ["Stück", "Pauschale", "Stunde"]},
        "unit_net": _MONEY,
        "net": _MONEY,
    },
    ["description", "quantity", "unit", "unit_net", "net"],
)

_TOTALS = _object(
    {
        "net": _MONEY,
        "vat_rate": {"type": "string", "pattern": r"^(0|[1-9][0-9]?)\.[0-9]{2}$"},
        "vat": _MONEY,
        "gross": _MONEY,
        "currency": {"type": "string", "const": "EUR"},
    },
    ["net", "vat_rate", "vat", "gross", "currency"],
)

RENDER_OFFER_PDF = {
    "name": "render_offer_pdf",
    "description": (
        "Validate offer facts and render the canonical German Glaswerk Rhein PDF. "
        "Afterwards use nc_file_find with the returned path to obtain its native preview link."
    ),
    "parameters": _object(
        {
            "case_id": {
                "type": "string",
                "pattern": r"^V-[0-9]{8}-[A-Z0-9]{4,12}$",
                "description": "Canonical 8020 case identifier.",
            },
            "customer": _CUSTOMER,
            "vehicle": _VEHICLE,
            "insurer": _INSURER,
            "issue_date": _DATE,
            "effective_date": _DATE,
            "valid_until": _DATE,
            "line_items": {
                "type": "array",
                "items": _LINE_ITEM,
                "minItems": 1,
                "maxItems": 20,
            },
            "totals": _TOTALS,
            "terms": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 500},
                "minItems": 1,
                "maxItems": 8,
            },
        },
        [
            "case_id",
            "customer",
            "vehicle",
            "insurer",
            "issue_date",
            "effective_date",
            "valid_until",
            "line_items",
            "totals",
            "terms",
        ],
    ),
}

EXTRACT_INVOICE_DOCUMENT = {
    "name": "extract_invoice_document",
    "description": (
        "Read one actor-owned Nextcloud PDF or XML invoice and return bounded text, "
        "source hash, extraction method, and page count. This operation never writes files."
    ),
    "parameters": _object(
        {
            "path": {
                "type": "string",
                "pattern": r"^/(?!.*(?:^|/)\.\.?/)[^\x00-\x1f\\]{1,1000}\.(?:pdf|PDF|xml|XML)$",
                "description": "Actor-relative path returned by nc_file_find.",
            }
        },
        ["path"],
    ),
}
