"""Authenticated fixed-route client with one bounded pricing retry."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx


_DEFAULT_BASE_URL = "http://glaswerk_fixture:8080/v1"
_ACTOR_RE = re.compile(r"^nc:[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")
_TOKEN_FILE_ENV = "GLASWERK_FIXTURE_TOKEN_FILE"
_BASE_URL_ENV = "GLASWERK_FIXTURE_BASE_URL"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_FIXED_RETRY_SECONDS = 0.05
_MAX_RETRY_AFTER_SECONDS = 2.0


def _base_url() -> str:
    raw = os.getenv(_BASE_URL_ENV, _DEFAULT_BASE_URL).strip().rstrip("/")
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ""
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != "/v1"
    ):
        return ""
    return raw


def _token() -> str:
    token_file = os.getenv(_TOKEN_FILE_ENV, "").strip()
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


def _error(code: str, message: str, *, attempts: int = 0, retryable: bool = False, status: int | None = None) -> str:
    payload: dict[str, Any] = {
        "success": False,
        "error": {"code": code, "message": message, "retryable": retryable},
        "attempts": attempts,
    }
    if status is not None:
        payload["status"] = status
    return json.dumps(payload, ensure_ascii=False)


def _context() -> tuple[str, str, str] | None:
    actor = _session_actor()
    if not actor:
        return None
    base_url = _base_url()
    token = _token()
    if not base_url or not token:
        return None
    return actor, base_url, token


def _headers(actor: str, token: str) -> dict[str, str]:
    return {
        "authorization": f"Bearer {token}",
        "x-hermes-actor-id": actor,
        "accept": "application/json",
    }


def _response(response: httpx.Response, attempts: int) -> str:
    if len(response.content) > _MAX_RESPONSE_BYTES:
        return _error("fixture_response_too_large", "The provider response was too large.", attempts=attempts)
    try:
        payload = response.json()
    except ValueError:
        return _error(
            "fixture_invalid_response", "The provider returned invalid JSON.",
            attempts=attempts, retryable=False, status=response.status_code,
        )
    if not isinstance(payload, dict):
        return _error(
            "fixture_invalid_response", "The provider returned an invalid document.",
            attempts=attempts, retryable=False, status=response.status_code,
        )
    payload["success"] = response.is_success and payload.get("success") is not False
    payload["status"] = response.status_code
    payload["attempts"] = attempts
    return json.dumps(payload, ensure_ascii=False)


def _read(method_path: str) -> str:
    context = _context()
    if context is None:
        return _error("fixture_context_required", "A trusted actor and configured provider are required.")
    actor, base_url, token = context
    try:
        with httpx.Client(timeout=httpx.Timeout(15.0, connect=3.0), follow_redirects=False) as http:
            response = http.get(f"{base_url}/{method_path}", headers=_headers(actor, token))
    except httpx.TimeoutException:
        return _error("fixture_timeout", "The provider timed out.", attempts=1, retryable=True)
    except httpx.RequestError:
        return _error("fixture_request_failed", "The provider request failed.", attempts=1, retryable=False)
    return _response(response, 1)


def list_accounts() -> str:
    return _read("bank/accounts")


def list_transactions(account_ref: str, cursor: str | None) -> str:
    path = f"bank/accounts/{quote(account_ref, safe='')}/transactions"
    if cursor is not None:
        path += f"?cursor={quote(cursor, safe='')}"
    return _read(path)


def _retry_delay(response: httpx.Response | None) -> float:
    if response is None:
        return _FIXED_RETRY_SECONDS
    raw = response.headers.get("Retry-After", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return _FIXED_RETRY_SECONDS
    return min(max(value, 0.0), _MAX_RETRY_AFTER_SECONDS)


def lookup_price(arguments: dict[str, Any]) -> str:
    context = _context()
    if context is None:
        return _error("fixture_context_required", "A trusted actor and configured provider are required.")
    actor, base_url, token = context
    response: httpx.Response | None = None
    for attempt in (1, 2):
        try:
            with httpx.Client(timeout=httpx.Timeout(5.0, connect=2.0), follow_redirects=False) as http:
                response = http.post(
                    f"{base_url}/pricing/lookups",
                    headers={**_headers(actor, token), "content-type": "application/json"},
                    json=arguments,
                )
        except httpx.TimeoutException:
            if attempt == 1:
                time.sleep(_retry_delay(None))
                continue
            return _error("pricing_timeout", "The pricing provider timed out.", attempts=2, retryable=True)
        except httpx.RequestError:
            return _error("pricing_request_failed", "The pricing provider request failed.", attempts=attempt, retryable=False)

        if response.status_code not in {429, 503}:
            return _response(response, attempt)
        if attempt == 1:
            time.sleep(_retry_delay(response))
            continue
        return _response(response, 2)
    return _error("pricing_request_failed", "The pricing provider request failed.", attempts=2)


def available() -> bool:
    base_url = _base_url()
    token = _token()
    if not base_url or not token:
        return False
    try:
        with httpx.Client(timeout=httpx.Timeout(3.0, connect=1.0), follow_redirects=False) as http:
            response = http.get(f"{base_url.removesuffix('/v1')}/health", headers={"accept": "application/json"})
        return response.status_code == 200
    except httpx.RequestError:
        return False
