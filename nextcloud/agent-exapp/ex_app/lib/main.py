from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import hashlib
import hmac
import logging
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .nextcloud_adapter import AdapterError, create_actor_adapter


LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def _actor_adapter(actor_uid: str):
    adapter = await create_actor_adapter(actor_uid)
    try:
        yield adapter
    finally:
        try:
            await adapter.close()
        except Exception:
            LOGGER.exception("failed to close actor-scoped Nextcloud adapter")

try:
    from nc_py_api.ex_app import AppAPIAuthMiddleware, LogLvl, set_handlers
except Exception:  # pragma: no cover - allows local smoke checks without AppAPI env
    AppAPIAuthMiddleware = None  # type: ignore[assignment]
    LogLvl = None  # type: ignore[assignment]
    set_handlers = None  # type: ignore[assignment]


APP_ID = os.getenv("APP_ID", "agent_backend")
APP_NAME = os.getenv("APP_DISPLAY_NAME", os.getenv("APP_NAME", "Agent ExApp Backend"))
AUTH_MODE = os.getenv("APPAPI_AUTH_MODE", "auto").lower()
PUBLIC_BASE_PATH = os.getenv("AGENT_PUBLIC_BASE_PATH", "/apps/agent").rstrip("/") or "/apps/agent"
RUNTIME_URL = os.getenv("AGENT_RUNTIME_URL", os.getenv("HERMES_DASHBOARD_URL", "http://hermes:9119")).rstrip("/")
RUNTIME_AUTH_MODE = os.getenv("AGENT_RUNTIME_AUTH_MODE", "basic").lower()
BRIDGE_URL = os.getenv("AGENT_BRIDGE_URL", "http://agent-bridge:8026").rstrip("/")
BRIDGE_TOKEN = ""
RUNTIME_COOKIE = ""
RUNTIME_COOKIE_EXPIRES_AT = 0.0

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}

DOWNSTREAM_HEADERS = {
    "cache-control",
    "content-disposition",
    "content-type",
    "etag",
    "last-modified",
}

NEXTCLOUD_USER_HEADER = "x-nextcloud-user-id"
REQUEST_ID_HEADER = "x-request-id"
ORIGINAL_METHOD_HEADER = "x-8020-original-method"
HERMES_ACTOR_HEADER = "x-hermes-actor-id"
_NEXTCLOUD_UID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")
_UNTRUSTED_ACTOR_FIELDS = frozenset(
    {
        "actor",
        "actor_id",
        "user_id",
        "nextcloud_user_id",
        "x-nextcloud-user-id",
        "x-hermes-actor-id",
    }
)

_FILES_WEBHOOK_URI = "/events/files"
_FILES_WEBHOOK_EVENTS = (
    r"OCP\Files\Events\Node\NodeCreatedEvent",
    r"OCP\Files\Events\Node\NodeWrittenEvent",
)


def _has_nextcloud_app_config() -> bool:
    return any(
        os.getenv(name)
        for name in (
            "NEXTCLOUD_URL",
            "nextcloud_url",
            "NC_APP_NEXTCLOUD_URL",
            "APP_API_NEXTCLOUD_URL",
        )
    )


def _ocs_payload(value: Any) -> Any:
    if isinstance(value, dict) and isinstance(value.get("ocs"), dict):
        return value["ocs"].get("data")
    return value


async def _reconcile_files_webhooks(nc: Any) -> None:
    """Ensure the ExApp owns the two native Files webhook registrations.

    Creating these registrations through the AppAPI-authenticated client is
    important: Nextcloud then records ``agent_backend`` as their owner and
    dispatches callbacks through ``PublicFunctions::exAppRequest``.  That hop
    supplies the signed actor consumed by :func:`files_source_event`.
    """
    owner_uid = _automation_owner_uid()
    if not _NEXTCLOUD_UID_RE.fullmatch(owner_uid):
        raise RuntimeError("Nextcloud source-event owner is not configured")

    raw = await nc.ocs(
        "GET",
        "/ocs/v2.php/apps/webhook_listeners/api/v1/webhooks",
        params={"uri": _FILES_WEBHOOK_URI},
    )
    listeners = _ocs_payload(raw)
    if not isinstance(listeners, list):
        raise RuntimeError("Nextcloud returned an invalid webhook-list response")

    expected_filter = {
        "event.node.path": rf"/^\/{re.escape(owner_uid)}\/files\/8020\/Eingang\//"
    }
    owned_by_event: dict[str, list[dict[str, Any]]] = {
        event: [] for event in _FILES_WEBHOOK_EVENTS
    }
    for listener in listeners:
        if (
            isinstance(listener, dict)
            and listener.get("appId") == APP_ID
            and listener.get("event") in owned_by_event
        ):
            owned_by_event[listener["event"]].append(listener)

    for event, existing in owned_by_event.items():
        desired = {
            "httpMethod": "POST",
            "uri": _FILES_WEBHOOK_URI,
            "event": event,
            "eventFilter": expected_filter,
            "userIdFilter": owner_uid,
            "headers": {},
            "authMethod": "none",
            "authData": {},
            "tokenNeeded": None,
        }
        exact = [
            item
            for item in existing
            if item.get("httpMethod") == "POST"
            and item.get("eventFilter") == expected_filter
            and item.get("userIdFilter") == owner_uid
        ]
        if not exact:
            await nc.ocs(
                "POST",
                "/ocs/v2.php/apps/webhook_listeners/api/v1/webhooks",
                json=desired,
            )
            continue
        # Keep setup idempotent if a previous enable attempt was interrupted.
        for duplicate in exact[1:]:
            raw_listener_id = duplicate.get("id")
            listener_id = (
                int(raw_listener_id)
                if isinstance(raw_listener_id, (int, str))
                and not isinstance(raw_listener_id, bool)
                and str(raw_listener_id).isdigit()
                else 0
            )
            if listener_id > 0:
                await nc.ocs(
                    "DELETE",
                    f"/ocs/v2.php/apps/webhook_listeners/api/v1/webhooks/{listener_id}",
                )


async def enabled_handler(enabled: bool, nc: Any) -> str:
    if enabled:
        await _reconcile_files_webhooks(nc)
    if LogLvl is not None and hasattr(nc, "log"):
        await nc.log(LogLvl.INFO, f"{APP_NAME} enabled={enabled}")
    return ""


APP = FastAPI(title=APP_NAME)

# Register AppAPI lifecycle routes before the agent proxy catch-all below.
# FastAPI resolves routes in declaration order, so deferring this to lifespan
# would make /heartbeat, /init and /enabled unreachable behind that catch-all.
if set_handlers is not None:
    set_handlers(APP, enabled_handler)

if AppAPIAuthMiddleware is not None and (
    AUTH_MODE == "required" or (AUTH_MODE == "auto" and _has_nextcloud_app_config())
):
    APP.add_middleware(AppAPIAuthMiddleware, disable_for=["internal/nextcloud*"])


@APP.get("/health")
async def health() -> dict[str, str | bool]:
    return {
        "status": "ok",
        "app": APP_ID,
        "external_app": True,
        "runtime_bridge": bool(BRIDGE_URL),
        "runtime_configured": bool(RUNTIME_URL),
    }

def _secret_from_env(name: str, file_name: str) -> str:
    direct = os.getenv(name, "").strip()
    if direct:
        return direct
    file_path = os.getenv(file_name, "").strip()
    if not file_path:
        return ""
    try:
        return Path(file_path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _runtime_basic_username() -> str:
    return _secret_from_env("AGENT_RUNTIME_BASIC_AUTH_USERNAME", "AGENT_RUNTIME_BASIC_AUTH_USERNAME_FILE")


def _runtime_basic_password() -> str:
    return _secret_from_env("AGENT_RUNTIME_BASIC_AUTH_PASSWORD", "AGENT_RUNTIME_BASIC_AUTH_PASSWORD_FILE")


def _runtime_session_token() -> str:
    return _secret_from_env("AGENT_RUNTIME_SESSION_TOKEN", "AGENT_RUNTIME_SESSION_TOKEN_FILE")


def _bridge_internal_token() -> str:
    global BRIDGE_TOKEN
    if not BRIDGE_TOKEN:
        BRIDGE_TOKEN = _secret_from_env("AGENT_BRIDGE_INTERNAL_TOKEN", "AGENT_BRIDGE_INTERNAL_TOKEN_FILE")
    return BRIDGE_TOKEN


def _nextcloud_internal_token() -> str:
    """Return the semantic-adapter secret, with the deployment bridge fallback."""
    token = _secret_from_env(
        "NEXTCLOUD_8020_INTERNAL_TOKEN", "NEXTCLOUD_8020_INTERNAL_TOKEN_FILE"
    )
    return token or _bridge_internal_token()


def _source_webhook_secret() -> str:
    token = _secret_from_env(
        "NEXTCLOUD_8020_WEBHOOK_SECRET", "NEXTCLOUD_8020_WEBHOOK_SECRET_FILE"
    )
    return token or _bridge_internal_token()


def _source_webhook_url() -> str:
    return os.getenv(
        "NEXTCLOUD_8020_WEBHOOK_URL",
        "http://hermes:8644/webhooks/nextcloud-8020",
    ).strip()


def _mail_delivery_id(database_id: int) -> str:
    if isinstance(database_id, bool) or not isinstance(database_id, int) or database_id < 1:
        raise ValueError("database_id must be a positive integer")
    return f"nextcloud-mail:database-id:v1:{database_id}"


def _mail_sent_delivery_id(message_id: str) -> str:
    if (
        not isinstance(message_id, str)
        or not message_id
        or len(message_id) > 998
        or any(ord(char) < 32 or ord(char) == 127 for char in message_id)
    ):
        raise ValueError("message_id must be a stable RFC Message-ID")
    digest = hashlib.sha256(message_id.encode("utf-8")).hexdigest()
    return f"nextcloud-mail:sent-message-id:v1:{digest}"


async def _forward_source_event(
    *, event_type: str, source: dict[str, str], delivery_id: str
) -> tuple[int, dict[str, Any]]:
    """Send one normalized source reference through Hermes' native HMAC route."""
    url = _source_webhook_url()
    secret = _source_webhook_secret()
    try:
        parsed = urlsplit(url)
    except ValueError:
        parsed = None
    if (
        not secret
        or parsed is None
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path != "/webhooks/nextcloud-8020"
    ):
        raise RuntimeError("source webhook is not configured")

    body = json.dumps(
        {"event_type": event_type, "source": source},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = hmac.new(
        secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256
    ).hexdigest()
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10.0, connect=3.0), follow_redirects=False
    ) as client:
        response = await client.post(
            url,
            content=body,
            headers={
                "content-type": "application/json",
                "x-request-id": delivery_id,
                "x-webhook-timestamp": timestamp,
                "x-webhook-signature-v2": signature,
            },
        )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code not in {200, 202} or not isinstance(payload, dict):
        raise RuntimeError("source webhook rejected the event")
    return response.status_code, payload


def _bearer_token(request: Request) -> str:
    scheme, separator, value = request.headers.get("authorization", "").partition(" ")
    if separator and scheme.lower() == "bearer":
        return value.strip()
    return ""


def _trusted_internal_actor(request: Request, expected_token: str) -> tuple[str, str | None]:
    """Authenticate the service first, then parse the trusted ``nc:<uid>`` actor."""
    supplied = _bearer_token(request)
    if not expected_token:
        return "", "not_configured"
    if not supplied or not hmac.compare_digest(supplied.encode(), expected_token.encode()):
        return "", "unauthorized"
    actor = request.headers.get(HERMES_ACTOR_HEADER, "").strip()
    if not actor.startswith("nc:"):
        return "", "actor_required"
    uid = actor[3:]
    if not _NEXTCLOUD_UID_RE.fullmatch(uid):
        return "", "actor_required"
    return uid, None


def _internal_service_authenticated(request: Request, expected_token: str) -> bool:
    supplied = _bearer_token(request)
    return bool(
        expected_token
        and supplied
        and hmac.compare_digest(supplied.encode(), expected_token.encode())
    )


def _request_target(path: str, request: Request) -> str:
    target = "/" + path.lstrip("/")
    if target == "/":
        target = "/"
    query = request.url.query
    return f"{target}?{query}" if query else target


def _bridge_request_target(path: str, request: Request) -> str:
    """Build a bridge target without forwarding client identity selectors."""
    target = "/" + path.lstrip("/")
    clean_query = [
        (key, value)
        for key, value in parse_qsl(request.url.query, keep_blank_values=True)
        if key.lower() not in _UNTRUSTED_ACTOR_FIELDS
    ]
    query = urlencode(clean_query, doseq=True)
    return f"{target}?{query}" if query else target


def _effective_request_method(request: Request) -> str:
    """Restore PATCH after the Nextcloud AppAPI proxy compatibility hop.

    AppAPI 33 exposes GET/POST/PUT/DELETE controller routes but no PATCH
    controller.  Caddy therefore converts only an actual public PATCH request
    to POST and overwrites this private marker.  Ordinary client POST requests
    have the marker stripped at the edge and cannot select an upstream method.
    """
    marker = request.headers.get(ORIGINAL_METHOD_HEADER, "").strip().upper()
    if request.method == "POST" and marker == "PATCH":
        return "PATCH"
    return request.method


def _strip_public_base_path(path: str) -> str:
    normalized = "/" + path.lstrip("/")
    if normalized == PUBLIC_BASE_PATH:
        return ""
    if normalized.startswith(PUBLIC_BASE_PATH + "/"):
        return normalized[len(PUBLIC_BASE_PATH) + 1 :]
    return path.lstrip("/")


def _upstream_request_headers(request: Request) -> dict[str, str]:
    headers: dict[str, str] = {
        "x-forwarded-prefix": PUBLIC_BASE_PATH,
        "x-forwarded-host": request.headers.get("host", ""),
        "x-forwarded-proto": request.headers.get("x-forwarded-proto", "https"),
    }
    for name in ("accept", "accept-language", "content-type", "range", "if-none-match", "if-modified-since"):
        value = request.headers.get(name)
        if value:
            headers[name] = value
    return headers


def _verified_nextcloud_uid(request: Request) -> str:
    """Return only the UID verified by AppAPIAuthMiddleware.

    AppAPIAuthMiddleware authenticates ``AUTHORIZATION-APP-API`` and stores
    the authenticated Nextcloud username in the ASGI scope.  Browser headers,
    query parameters, and request bodies are deliberately not fallbacks.
    """
    uid = request.scope.get("username")
    if not isinstance(uid, str) or not _NEXTCLOUD_UID_RE.fullmatch(uid):
        return ""
    return uid


def _strip_untrusted_actor_fields(body: bytes, content_type: str) -> bytes:
    """Remove top-level client identity selectors from JSON API payloads."""
    if not body or "application/json" not in content_type.lower():
        return body
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return body
    if not isinstance(payload, dict):
        return body
    clean = {
        key: value
        for key, value in payload.items()
        if str(key).lower() not in _UNTRUSTED_ACTOR_FIELDS
    }
    if len(clean) == len(payload):
        return body
    return json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _downstream_response_headers(headers: httpx.Headers) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in headers.items():
        lower = key.lower()
        if lower in HOP_BY_HOP_HEADERS:
            continue
        if lower in DOWNSTREAM_HEADERS:
            result[key] = value
    return result


def _rewrite_location(value: str) -> str:
    if not value.startswith("/"):
        return value
    if value.startswith(PUBLIC_BASE_PATH + "/") or value == PUBLIC_BASE_PATH:
        return value
    return f"{PUBLIC_BASE_PATH}{value}"


async def _runtime_login(client: httpx.AsyncClient) -> str:
    global RUNTIME_COOKIE, RUNTIME_COOKIE_EXPIRES_AT
    if RUNTIME_AUTH_MODE != "basic":
        return ""
    if RUNTIME_COOKIE and RUNTIME_COOKIE_EXPIRES_AT > time.time():
        return RUNTIME_COOKIE

    username = _runtime_basic_username()
    password = _runtime_basic_password()
    if not username or not password:
        raise RuntimeError("runtime basic auth is not configured")

    response = await client.post(
        f"{RUNTIME_URL}/auth/password-login",
        headers={
            "accept": "application/json",
            "content-type": "application/json",
            "x-forwarded-prefix": PUBLIC_BASE_PATH,
        },
        json={
            "provider": "basic",
            "username": username,
            "password": password,
            "next": "/",
        },
        follow_redirects=False,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"runtime password login failed: HTTP {response.status_code}")

    cookies = []
    for cookie in response.headers.get_list("set-cookie"):
        first = cookie.split(";", 1)[0].strip()
        if first:
            cookies.append(first)
    if not cookies:
        raise RuntimeError("runtime password login returned no session cookie")

    RUNTIME_COOKIE = "; ".join(cookies)
    RUNTIME_COOKIE_EXPIRES_AT = time.time() + 300
    return RUNTIME_COOKIE


async def _runtime_headers(request: Request, client: httpx.AsyncClient) -> dict[str, str]:
    headers = _upstream_request_headers(request)
    if RUNTIME_AUTH_MODE == "basic":
        headers["cookie"] = await _runtime_login(client)
    else:
        token = _runtime_session_token()
        if token:
            headers["x-hermes-session-token"] = token
    return headers


async def _proxy_bridge_api(path: str, request: Request) -> Response:
    uid = _verified_nextcloud_uid(request)
    if not uid:
        return JSONResponse(
            {
                "status": "nextcloud_actor_required",
                "message": "A verified Nextcloud user is required.",
            },
            status_code=401,
        )

    token = _bridge_internal_token()
    if not BRIDGE_URL or not token:
        return JSONResponse(
            {
                "status": "bridge_not_configured",
                "message": "Set AGENT_BRIDGE_URL and AGENT_BRIDGE_INTERNAL_TOKEN_FILE.",
            },
            status_code=503,
        )

    target_path = _bridge_request_target(f"api/{path}", request)
    body = _strip_untrusted_actor_fields(
        await request.body(), request.headers.get("content-type", "")
    )
    headers = _upstream_request_headers(request)
    headers["authorization"] = f"Bearer {token}"
    headers[NEXTCLOUD_USER_HEADER] = uid
    request_id = request.headers.get(REQUEST_ID_HEADER, "").strip()
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id

    method = _effective_request_method(request)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0), follow_redirects=False) as client:
            upstream = await client.request(
                method,
                f"{BRIDGE_URL}{target_path}",
                headers=headers,
                content=body if method not in {"GET", "HEAD"} else None,
            )
    except Exception as exc:
        return JSONResponse({"status": "bridge_proxy_failed", "message": str(exc)}, status_code=502)

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=_downstream_response_headers(upstream.headers),
        media_type=upstream.headers.get("content-type"),
    )


async def _proxy_runtime(path: str, request: Request) -> Response:
    if not RUNTIME_URL:
        return JSONResponse({"status": "runtime_not_configured"}, status_code=503)

    target_path = _request_target(path, request)
    body = await request.body()

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0), follow_redirects=False) as client:
            headers = await _runtime_headers(request, client)
            upstream = await client.request(
                request.method,
                f"{RUNTIME_URL}{target_path}",
                headers=headers,
                content=body if request.method not in {"GET", "HEAD"} else None,
            )
            if upstream.status_code == 401 and RUNTIME_AUTH_MODE == "basic":
                global RUNTIME_COOKIE, RUNTIME_COOKIE_EXPIRES_AT
                RUNTIME_COOKIE = ""
                RUNTIME_COOKIE_EXPIRES_AT = 0
                headers = await _runtime_headers(request, client)
                upstream = await client.request(
                    request.method,
                    f"{RUNTIME_URL}{target_path}",
                    headers=headers,
                    content=body if request.method not in {"GET", "HEAD"} else None,
                )
    except Exception as exc:
        return JSONResponse({"status": "runtime_proxy_failed", "message": str(exc)}, status_code=502)

    headers = _downstream_response_headers(upstream.headers)
    if "location" in upstream.headers:
        headers["location"] = _rewrite_location(upstream.headers["location"])

    content = upstream.content
    content_type = upstream.headers.get("content-type", "")
    if "text/html" in content_type:
        text = content.decode(upstream.encoding or "utf-8", errors="replace")
        text = text.replace('window.__HERMES_BASE_PATH__=""', f'window.__HERMES_BASE_PATH__="{PUBLIC_BASE_PATH}"')
        content = text.encode("utf-8")
        headers.pop("content-length", None)

    return Response(
        content=content,
        status_code=upstream.status_code,
        headers=headers,
        media_type=content_type or None,
    )


@APP.get("/internal/nextcloud/capabilities")
async def internal_nextcloud_capabilities(request: Request) -> JSONResponse:
    expected_token = _nextcloud_internal_token()
    if not expected_token:
        return JSONResponse({"success": False, "error": {"code": "adapter_not_configured", "message": "Internal Nextcloud adapter authentication is not configured."}}, status_code=503)
    if not _internal_service_authenticated(request, expected_token):
        return JSONResponse({"success": False, "error": {"code": "unauthorized", "message": "Internal service authentication failed."}}, status_code=401)
    probe_uid = os.getenv("NEXTCLOUD_8020_CAPABILITY_USER", "").strip()
    if not _NEXTCLOUD_UID_RE.fullmatch(probe_uid):
        return JSONResponse(
            {
                "success": True,
                "capabilities": {
                    "files": False, "mail_read": False, "mail_draft": False,
                    "contacts": False, "calendar": False, "deck": False,
                    "notifications": False,
                },
                "versions": {"mail": os.getenv("NEXTCLOUD_8020_MAIL_VERSION", "").strip() or None},
            }
        )
    try:
        async with _actor_adapter(probe_uid) as adapter:
            details = (await adapter.capabilities({}))["capabilities"]
    except Exception:
        return JSONResponse(
            {"success": False, "error": {"code": "capability_probe_failed", "message": "Nextcloud capability probing failed."}},
            status_code=503,
        )
    flags = {
        "files": bool(details["files"]["available"]),
        "mail_read": bool(details["mail"]["available"]),
        "mail_draft": bool(details["mail_draft"]["available"]),
        "contacts": bool(details["contacts"]["available"]),
        "calendar": bool(details["calendar"]["available"]),
        "deck": bool(details["deck"]["available"]),
        "notifications": bool(details["notifications"]["available"]),
    }
    return JSONResponse(
        {"success": True, "capabilities": flags, "versions": {name: item.get("version") for name, item in details.items()}}
    )


@APP.post("/internal/nextcloud/{operation}")
async def internal_nextcloud(operation: str, request: Request) -> JSONResponse:
    expected_token = _nextcloud_internal_token()
    actor_uid, auth_error = _trusted_internal_actor(request, expected_token)
    if auth_error == "not_configured":
        return JSONResponse(
            {"status": "adapter_not_configured", "message": "Internal Nextcloud adapter authentication is not configured."},
            status_code=503,
        )
    if auth_error == "unauthorized":
        return JSONResponse(
            {"status": "unauthorized", "message": "Internal service authentication failed."},
            status_code=401,
        )
    if auth_error:
        return JSONResponse(
            {"status": "nextcloud_actor_required", "message": "A trusted nc:<uid> actor is required."},
            status_code=401,
        )
    try:
        arguments = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(
            {"status": "invalid_request", "message": "A JSON request object is required."},
            status_code=400,
        )
    if not isinstance(arguments, dict):
        return JSONResponse(
            {"success": False, "error": {"code": "invalid_request", "message": "Arguments must be a JSON object."}},
            status_code=400,
        )
    try:
        async with _actor_adapter(actor_uid) as adapter:
            result = await adapter.dispatch(operation, arguments)
    except AdapterError as exc:
        body: dict[str, Any] = {"success": False, "error": {"code": exc.code, "message": exc.message}}
        if exc.details:
            body["error"]["details"] = exc.details
        return JSONResponse(body, status_code=exc.status_code)
    except Exception:
        # Upstream exception strings may contain URLs or configuration.  Keep
        # the token and service topology out of model-visible results.
        LOGGER.exception("semantic Nextcloud operation failed: %s", operation)
        return JSONResponse(
            {"success": False, "error": {"code": "nextcloud_operation_failed", "message": "Nextcloud could not complete the operation."}},
            status_code=502,
        )
    return JSONResponse({"success": True, "operation": operation, "result": result})


_MAIL_EVENT_PATH_RE = re.compile(r"^/ocs/v2\.php/apps/mail/message/([1-9][0-9]*)$")
_MAIL_EVENT_REFERENCE_RE = re.compile(
    r"^nextcloud-mail:new-message:v1:[0-9a-f]{64}$"
)
_MAIL_SENT_EVENT_REFERENCE_RE = re.compile(
    r"^nextcloud-mail:message-sent:v1:[0-9a-f]{64}$"
)
_FILES_EVENT_CLASSES = frozenset(
    {
        r"OCP\Files\Events\Node\NodeCreatedEvent",
        r"OCP\Files\Events\Node\NodeWrittenEvent",
    }
)
_FILES_EVENT_MAX_BYTES = 64 * 1024
_FILES_EVENT_ETAG_RE = re.compile(r'^[^\x00-\x1f\x7f]{1,256}$')


def _automation_owner_uid() -> str:
    """Return the server-configured actor for Nextcloud source events."""
    return os.getenv("NEXTCLOUD_8020_AUTOMATION_OWNER", "").strip()


async def _closed_event_payload(request: Request) -> dict[str, Any] | None:
    """Decode a small webhook payload without allowing an unbounded body."""
    content_length = request.headers.get("content-length", "").strip()
    if content_length:
        try:
            if int(content_length) < 0 or int(content_length) > _FILES_EVENT_MAX_BYTES:
                return None
        except ValueError:
            return None
    body = await request.body()
    if len(body) > _FILES_EVENT_MAX_BYTES:
        return None
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _files_delivery_id(file_id: str, etag: str) -> str:
    state = json.dumps(
        {"etag": etag, "file_id": file_id},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return "nextcloud-files:file-state:v1:" + hashlib.sha256(state).hexdigest()


@APP.post("/events/files")
async def files_source_event(request: Request) -> JSONResponse:
    """Normalize one AppAPI-authenticated Files event into a source reference.

    Webhook metadata is never treated as file authority.  The selected node is
    looked up again through the signed actor before its current path and ETag
    are forwarded to Hermes.
    """
    signed_uid = _verified_nextcloud_uid(request)
    owner_uid = _automation_owner_uid()
    if not signed_uid:
        return JSONResponse(
            {"accepted": False, "status": "nextcloud_actor_required"}, status_code=401
        )
    if not _NEXTCLOUD_UID_RE.fullmatch(owner_uid):
        return JSONResponse(
            {"accepted": False, "status": "event_owner_not_configured"},
            status_code=503,
        )

    payload = await _closed_event_payload(request)
    if payload is None or set(payload) != {"event", "user", "time", "authentication"}:
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)
    event = payload.get("event")
    user = payload.get("user")
    event_time = payload.get("time")
    authentication = payload.get("authentication")
    if (
        not isinstance(event, dict)
        or set(event) != {"class", "node"}
        or not isinstance(user, dict)
        or set(user) != {"uid", "displayName"}
        or not isinstance(user.get("uid"), str)
        or not isinstance(user.get("displayName"), str)
        or isinstance(event_time, bool)
        or not isinstance(event_time, int)
        or event_time < 0
        # PHP serializes an empty token map as [] while populated token maps
        # are JSON objects.  This listener requests no ephemeral tokens, so
        # accept only either empty representation.
        or authentication not in ({}, [])
    ):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)
    if signed_uid != owner_uid or user["uid"] != signed_uid:
        return JSONResponse({"accepted": False, "status": "actor_mismatch"}, status_code=403)

    node_ref = event.get("node")
    if (
        event.get("class") not in _FILES_EVENT_CLASSES
        or not isinstance(node_ref, dict)
        or set(node_ref) != {"id", "path"}
        or isinstance(node_ref.get("id"), bool)
        or not isinstance(node_ref.get("id"), int)
        or node_ref["id"] <= 0
        or not isinstance(node_ref.get("path"), str)
    ):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)

    event_path = node_ref["path"]
    expected_prefix = f"/{owner_uid}/files/8020/Eingang/"
    if not event_path.startswith(expected_prefix) or any(
        part in {"", ".", ".."} for part in event_path[len(expected_prefix) :].split("/")
    ):
        return JSONResponse({"accepted": False, "status": "source_scope_denied"}, status_code=403)

    try:
        async with _actor_adapter(signed_uid) as adapter:
            node = await adapter.nc.files.by_id(node_ref["id"])
    except Exception:
        return JSONResponse(
            {"accepted": False, "status": "source_lookup_failed"}, status_code=502
        )
    if node is None:
        return JSONResponse({"accepted": False, "status": "source_not_found"}, status_code=404)

    event_file_id = str(getattr(getattr(node, "info", None), "fileid", ""))
    file_id = str(getattr(node, "file_id", ""))
    raw_actor_path = str(getattr(node, "user_path", ""))
    actor_path = "/" + raw_actor_path.lstrip("/")
    etag = str(getattr(node, "etag", ""))
    current_event_path = f"/{signed_uid}/files{actor_path}"
    if (
        event_file_id != str(node_ref["id"])
        or not file_id
        or current_event_path != event_path
        or not actor_path.startswith("/8020/Eingang/")
        or bool(getattr(node, "is_dir", False))
        or not _FILES_EVENT_ETAG_RE.fullmatch(etag)
    ):
        return JSONResponse({"accepted": False, "status": "stale_source"}, status_code=409)

    source = {
        "kind": "nextcloud_file",
        "file_id": file_id,
        "path": actor_path,
        "etag": etag,
    }
    delivery_id = _files_delivery_id(file_id, etag)
    try:
        upstream_status, upstream = await _forward_source_event(
            event_type="files", source=source, delivery_id=delivery_id
        )
    except Exception:
        return JSONResponse(
            {"accepted": False, "status": "event_forwarding_failed"},
            status_code=503,
        )
    duplicate = upstream_status == 200 and upstream.get("status") == "duplicate"
    scheduled = upstream_status == 200 and upstream.get("status") == "ignored"
    if upstream_status == 200 and not duplicate and not scheduled:
        return JSONResponse(
            {"accepted": False, "status": "event_forwarding_rejected"},
            status_code=502,
        )
    return JSONResponse(
        {
            "accepted": True,
            "status": "duplicate" if duplicate else "scheduled" if scheduled else "accepted",
            "delivery_id": delivery_id,
        },
        status_code=200 if duplicate else 202,
    )


@APP.post("/events/mail/new-message")
async def mail_new_message_event(request: Request) -> JSONResponse:
    owner_uid = _verified_nextcloud_uid(request)
    if not owner_uid:
        return JSONResponse(
            {"accepted": False, "status": "nextcloud_actor_required"}, status_code=401
        )
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)
    if not isinstance(payload, dict) or set(payload) != {"message_uri", "event_reference"}:
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)
    message_uri = payload.get("message_uri")
    event_reference = payload.get("event_reference")
    nextcloud_url = os.getenv("NEXTCLOUD_URL", "").strip()
    try:
        message_parts = urlsplit(message_uri) if isinstance(message_uri, str) else None
        nextcloud_parts = urlsplit(nextcloud_url)
    except ValueError:
        message_parts = None
        nextcloud_parts = None
    expected_reference = (
        "nextcloud-mail:new-message:v1:"
        + hashlib.sha256(message_uri.encode("utf-8")).hexdigest()
        if isinstance(message_uri, str)
        else ""
    )
    message_match = (
        _MAIL_EVENT_PATH_RE.fullmatch(message_parts.path)
        if message_parts is not None
        else None
    )
    if (
        message_parts is None
        or nextcloud_parts is None
        or message_parts.scheme != nextcloud_parts.scheme
        or message_parts.netloc != nextcloud_parts.netloc
        or message_match is None
        or message_parts.query
        or message_parts.fragment
        or not isinstance(event_reference, str)
        or not _MAIL_EVENT_REFERENCE_RE.fullmatch(event_reference)
        or not hmac.compare_digest(event_reference, expected_reference)
    ):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)
    native_message_id: str | None = None
    lookup_error: Exception | None = None
    try:
        database_id = int(message_match.group(1))
    except Exception as exc:
        lookup_error = exc
    if lookup_error is None:
        # Mail's event is emitted at the edge of its cache transaction.  The
        # exact message route or Inbox listing can trail that event briefly.
        # Retry only this actor-bound read; never forward an unverified source.
        try:
            async with _actor_adapter(owner_uid) as adapter:
                for attempt, delay in enumerate((0.0, 0.25, 0.5, 1.0)):
                    if delay:
                        await asyncio.sleep(delay)
                    try:
                        native_message_id = await adapter.inbox_message_id(
                            database_id
                        )
                        lookup_error = None
                    except Exception as exc:
                        lookup_error = exc
                        native_message_id = None
                    if native_message_id is not None or attempt == 3:
                        break
        except Exception as exc:
            lookup_error = exc
    if lookup_error is not None:
        return JSONResponse(
            {"accepted": False, "status": "source_lookup_failed"}, status_code=503
        )
    if native_message_id is None:
        return JSONResponse(
            {"accepted": False, "status": "ignored_non_inbox"}, status_code=200
        )
    source = {
        "kind": "nextcloud_mail_message",
        "message_uri": message_uri,
        "event_reference": event_reference,
    }
    try:
        upstream_status, upstream = await _forward_source_event(
            event_type="mail",
            source=source,
            delivery_id=_mail_delivery_id(database_id),
        )
    except Exception:
        return JSONResponse(
            {"accepted": False, "status": "event_forwarding_failed"},
            status_code=503,
        )
    duplicate = upstream_status == 200 and upstream.get("status") == "duplicate"
    if upstream_status == 200 and not duplicate:
        return JSONResponse(
            {"accepted": False, "status": "event_forwarding_rejected"},
            status_code=502,
        )
    return JSONResponse(
        {
            "accepted": True,
            "status": "duplicate" if duplicate else "accepted",
            "delivery_id": _mail_delivery_id(database_id),
        },
        status_code=200 if duplicate else 202,
    )


@APP.post("/events/mail/message-sent")
async def mail_message_sent_event(request: Request) -> JSONResponse:
    """Forward one successful native Mail send as a durable Hermes event.

    The typed Nextcloud Mail event is the authority that SMTP accepted the
    message. Its raw MIME Message-ID is stable across the later IMAP Sent copy,
    allowing the workflow to resolve and validate the exact native Sent row.
    """
    owner_uid = _verified_nextcloud_uid(request)
    automation_owner = _automation_owner_uid()
    if not owner_uid:
        return JSONResponse(
            {"accepted": False, "status": "nextcloud_actor_required"}, status_code=401
        )
    if not _NEXTCLOUD_UID_RE.fullmatch(automation_owner):
        return JSONResponse(
            {"accepted": False, "status": "event_owner_not_configured"},
            status_code=503,
        )
    if owner_uid != automation_owner:
        return JSONResponse(
            {"accepted": False, "status": "actor_mismatch"}, status_code=403
        )
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)
    expected_fields = {
        "account_id",
        "local_message_id",
        "message_id",
        "subject",
        "event_reference",
    }
    if not isinstance(payload, dict) or set(payload) != expected_fields:
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)

    account_id = payload.get("account_id")
    local_message_id = payload.get("local_message_id")
    message_id = payload.get("message_id")
    subject = payload.get("subject")
    event_reference = payload.get("event_reference")
    if (
        not isinstance(account_id, str)
        or not account_id.isdigit()
        or int(account_id) < 1
        or not isinstance(local_message_id, str)
        or not local_message_id.isdigit()
        or int(local_message_id) < 1
        or not isinstance(message_id, str)
        or not message_id
        or len(message_id) > 998
        or any(ord(char) < 32 or ord(char) == 127 for char in message_id)
        or not isinstance(subject, str)
        or not subject
        or len(subject) > 998
        or any(ord(char) < 32 or ord(char) == 127 for char in subject)
        or not isinstance(event_reference, str)
        or not _MAIL_SENT_EVENT_REFERENCE_RE.fullmatch(event_reference)
    ):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)

    reference_state = "\0".join((account_id, local_message_id, message_id))
    expected_reference = (
        "nextcloud-mail:message-sent:v1:"
        + hashlib.sha256(reference_state.encode("utf-8")).hexdigest()
    )
    if not hmac.compare_digest(event_reference, expected_reference):
        return JSONResponse({"accepted": False, "status": "invalid_event"}, status_code=400)

    sent_message_ref: str | None = None
    lookup_error: Exception | None = None
    # Mail emits MessageSentEvent after SMTP acceptance but immediately before
    # its native CopySentMessageHandler. Resolve the actor's synchronized Sent
    # row here so Hermes never has to infer a successful send from the edge
    # event alone.
    try:
        async with _actor_adapter(owner_uid) as adapter:
            for attempt, delay in enumerate((0.0, 0.25, 0.5, 1.0, 2.0)):
                if delay:
                    await asyncio.sleep(delay)
                try:
                    sent_message_ref = await adapter.sent_message_ref(
                        int(account_id), message_id
                    )
                    lookup_error = None
                except Exception as exc:
                    lookup_error = exc
                    sent_message_ref = None
                if sent_message_ref is not None or attempt == 4:
                    break
    except Exception as exc:
        lookup_error = exc
    if lookup_error is not None or sent_message_ref is None:
        return JSONResponse(
            {"accepted": False, "status": "source_lookup_failed"}, status_code=503
        )

    source = {
        "kind": "nextcloud_mail_sent",
        "account_id": account_id,
        "local_message_id": local_message_id,
        "message_ref": sent_message_ref,
        "message_id": message_id,
        "subject": subject,
        "event_reference": event_reference,
    }
    delivery_id = _mail_sent_delivery_id(message_id)
    try:
        upstream_status, upstream = await _forward_source_event(
            event_type="mail", source=source, delivery_id=delivery_id
        )
    except Exception:
        return JSONResponse(
            {"accepted": False, "status": "event_forwarding_failed"},
            status_code=503,
        )
    duplicate = upstream_status == 200 and upstream.get("status") == "duplicate"
    if upstream_status == 200 and not duplicate:
        return JSONResponse(
            {"accepted": False, "status": "event_forwarding_rejected"},
            status_code=502,
        )
    return JSONResponse(
        {
            "accepted": True,
            "status": "duplicate" if duplicate else "accepted",
            "delivery_id": delivery_id,
        },
        status_code=200 if duplicate else 202,
    )


@APP.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
async def proxy_api(path: str, request: Request) -> Response:
    return await _proxy_bridge_api(path, request)


@APP.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
async def proxy_ui(path: str, request: Request) -> Response:
    normalized_path = _strip_public_base_path(path)
    if normalized_path == "":
        normalized_path = "__agent_root"
    if normalized_path == "api" or normalized_path.startswith("api/"):
        api_path = normalized_path[4:] if normalized_path.startswith("api/") else ""
        return await _proxy_bridge_api(api_path, request)
    quoted_path = quote(normalized_path, safe="/.-_~")
    return await _proxy_runtime(quoted_path, request)


def main() -> None:
    import uvicorn

    uvicorn.run(
        "ex_app.lib.main:APP",
        host=os.getenv("NEXTCLOUD_8020_BIND_HOST", os.getenv("APP_HOST", "0.0.0.0")),
        port=int(os.getenv("APP_PORT", "23000")),
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
