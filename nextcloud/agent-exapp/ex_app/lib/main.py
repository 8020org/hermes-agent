from __future__ import annotations

import json
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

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


async def enabled_handler(enabled: bool, nc: Any) -> str:
    if LogLvl is not None and hasattr(nc, "log"):
        await nc.log(LogLvl.INFO, f"{APP_NAME} enabled={enabled}")
    return ""


@asynccontextmanager
async def lifespan(app: FastAPI):
    if set_handlers is not None:
        set_handlers(app, enabled_handler)
    yield


APP = FastAPI(title=APP_NAME, lifespan=lifespan)

if AppAPIAuthMiddleware is not None and (
    AUTH_MODE == "required" or (AUTH_MODE == "auto" and _has_nextcloud_app_config())
):
    APP.add_middleware(AppAPIAuthMiddleware)


@APP.get("/heartbeat")
async def heartbeat() -> dict[str, str]:
    return {"status": "ok"}


@APP.get("/health")
async def health() -> dict[str, str | bool]:
    return {
        "status": "ok",
        "app": APP_ID,
        "external_app": True,
        "runtime_bridge": bool(BRIDGE_URL),
        "runtime_configured": bool(RUNTIME_URL),
    }


@APP.post("/init")
async def init() -> dict[str, str]:
    return {}


@APP.put("/enabled")
async def enabled(enabled: bool, request: Request) -> JSONResponse:
    # AppAPI's default handler shape is {"error": ""}; keep that contract.
    return JSONResponse(content={"error": ""})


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
        host=os.getenv("APP_HOST", "0.0.0.0"),
        port=int(os.getenv("APP_PORT", "23000")),
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
