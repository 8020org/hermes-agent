"""Exact, closed model-facing schemas for the external fixture inputs."""

from __future__ import annotations


def _schema(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    parameters = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        parameters["required"] = required
    return {"name": name, "description": description, "parameters": parameters}


BANK_LIST_ACCOUNTS = _schema(
    "bank_list_accounts",
    "List the read-only bank accounts available to the current 8020 user.",
    {},
)

BANK_LIST_TRANSACTIONS = _schema(
    "bank_list_transactions",
    "Read one replay-safe page of booked bank transactions. Continue with next_cursor until it is null.",
    {
        "account_ref": {"type": "string", "enum": ["demo-main-eur"]},
        "cursor": {"type": "string", "pattern": "^[0-9]{1,4}$"},
    },
    ["account_ref"],
)

_VEHICLE = {
    "type": "object",
    "properties": {
        "make": {"type": "string", "minLength": 1, "maxLength": 80},
        "model": {"type": "string", "minLength": 1, "maxLength": 120},
        "vin": {"type": "string", "pattern": "^[A-HJ-NPR-Z0-9]{17}$"},
    },
    "required": ["make", "model", "vin"],
    "additionalProperties": False,
}

LOOKUP_PRICE = _schema(
    "lookup_price",
    "Look up a stable, itemized net price for one complete windshield-replacement case.",
    {
        "case_ref": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$"},
        "vehicle": _VEHICLE,
        "service": {"type": "string", "enum": ["Frontscheibentausch"]},
        "options": {
            "type": "array",
            "items": {"type": "string", "enum": ["Regensensor", "Frontkamera", "ADAS-Kalibrierung"]},
            "maxItems": 3,
        },
        "effective_date": {"type": "string", "format": "date"},
        "idempotency_key": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$"},
    },
    ["case_ref", "vehicle", "service", "options", "effective_date", "idempotency_key"],
)
