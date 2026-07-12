"""Fixed authenticated client for the Agent ExApp semantic boundary."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx


_DEFAULT_EXAPP_BASE = "http://agent_backend:23000/internal/nextcloud"
_ACTOR_RE = re.compile(r"^nc:[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")
_OPERATIONS = frozenset(
    {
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
        "nc_offer_pdf_write",
    }
)
_FORBIDDEN_ARGUMENTS = frozenset(
    {"actor", "actor_id", "user_id", "url", "method", "header", "headers"}
)
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _base_url() -> str:
    raw = os.getenv("NEXTCLOUD_8020_BASE_URL", _DEFAULT_EXAPP_BASE).strip().rstrip("/")
    try:
        parsed = urlsplit(raw)
        hostname = parsed.hostname
    except ValueError:
        return ""
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != "/internal/nextcloud"
    ):
        return ""
    return raw


def _token() -> str:
    token_file = os.getenv("NEXTCLOUD_8020_TOKEN_FILE", "").strip()
    if not token_file:
        return ""
    try:
        return Path(token_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _session_actor() -> str:
    try:
        from gateway.session_context import get_session_env

        actor = get_session_env("HERMES_SESSION_USER_ID")
    except Exception:
        return ""
    actor = str(actor or "").strip()
    return actor if _ACTOR_RE.fullmatch(actor) else ""


def _error(code: str, message: str, **extra: Any) -> str:
    return json.dumps(
        {"success": False, "error": {"code": code, "message": message}, **extra},
        ensure_ascii=False,
    )


def _safe_payload_json(payload: dict[str, Any], token: str) -> str:
    encoded = json.dumps(payload, ensure_ascii=False)
    return encoded.replace(token, "[REDACTED]") if token else encoded


def call(operation: str, arguments: dict[str, Any]) -> str:
    """Call one fixed semantic operation as the trusted current session user."""
    if operation not in _OPERATIONS:
        return _error("unsupported_operation", "The semantic operation is not available.")
    if not isinstance(arguments, dict):
        return _error("invalid_arguments", "Tool arguments must be an object.")
    forbidden = sorted(_FORBIDDEN_ARGUMENTS.intersection(arguments))
    if forbidden:
        return _error(
            "identity_or_transport_argument_rejected",
            "Identity and transport selection are controlled by the server.",
            rejected=forbidden,
        )

    actor = _session_actor()
    if not actor:
        return _error(
            "nextcloud_actor_required",
            "A trusted canonical Nextcloud session user is required.",
        )
    base_url = _base_url()
    token = _token()
    if not base_url or not token:
        return _error("nextcloud_adapter_unavailable", "The Nextcloud adapter is not configured.")

    try:
        with httpx.Client(timeout=httpx.Timeout(30.0, connect=5.0), follow_redirects=False) as http:
            response = http.post(
                f"{base_url}/{operation}",
                headers={
                    "authorization": f"Bearer {token}",
                    "x-hermes-actor-id": actor,
                    "accept": "application/json",
                    "content-type": "application/json",
                },
                json=arguments,
            )
    except Exception as exc:
        return _error(
            "nextcloud_adapter_request_failed",
            f"The Nextcloud adapter request failed: {type(exc).__name__}.",
        )

    if len(response.content) > _MAX_RESPONSE_BYTES:
        return _error("nextcloud_adapter_response_too_large", "The Nextcloud adapter response was too large.")
    try:
        payload = response.json()
    except ValueError:
        return _error(
            "nextcloud_adapter_invalid_response",
            "The Nextcloud adapter returned an invalid response.",
            status=response.status_code,
        )
    if not isinstance(payload, dict):
        return _error(
            "nextcloud_adapter_invalid_response",
            "The Nextcloud adapter returned an invalid response.",
            status=response.status_code,
        )
    payload["success"] = response.is_success and payload.get("success") is not False
    payload["status"] = response.status_code
    return _safe_payload_json(payload, token)


def _capability_available(name: str) -> bool:
    base_url = _base_url()
    token = _token()
    if not base_url or not token:
        return False
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0, connect=2.0), follow_redirects=False) as http:
            response = http.get(
                f"{base_url}/capabilities",
                headers={"authorization": f"Bearer {token}", "accept": "application/json"},
            )
        if not response.is_success or len(response.content) > _MAX_RESPONSE_BYTES:
            return False
        payload = response.json()
    except Exception:
        return False
    capabilities = payload.get("capabilities") if isinstance(payload, dict) else None
    return bool(capabilities.get(name) is True) if isinstance(capabilities, dict) else False


def files_available() -> bool:
    return _capability_available("files")


def mail_read_available() -> bool:
    return _capability_available("mail_read")


def mail_draft_available() -> bool:
    return _capability_available("mail_draft")


def contacts_available() -> bool:
    return _capability_available("contacts")


def calendar_available() -> bool:
    return _capability_available("calendar")


def deck_available() -> bool:
    return _capability_available("deck")


def notifications_available() -> bool:
    return _capability_available("notifications")
