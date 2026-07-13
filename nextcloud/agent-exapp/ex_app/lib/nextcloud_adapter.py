"""Actor-scoped semantic Nextcloud operations for the 8020 ExApp.

This module deliberately is not an HTTP client facade.  Callers select one of
the operations in ``OPERATIONS`` and provide only that operation's closed
argument set.  The authenticated route in :mod:`ex_app.lib.main` supplies the
actor; actor IDs, URLs, methods, headers, credentials and admin fallbacks are
not part of this interface.
"""

from __future__ import annotations

import base64
import csv
import dataclasses
import hashlib
import html
import io
import os
import re
from datetime import datetime, timezone
from email.utils import parseaddr
from typing import Any, Awaitable, Callable
from urllib.parse import quote

try:
    from nc_py_api import NextcloudException
except ImportError:  # pragma: no cover - local adapter unit tests use fakes
    class NextcloudException(Exception):
        status_code = 0


MAIL_DRAFT_VERSION = "5.10.7"
DECK_BOARD_ID = 2
DECK_STACK_IDS = frozenset({5, 6, 7, 8})
DEFAULT_ADDRESSBOOK = "contacts"
DEFAULT_CALENDAR = "personal"

_UID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@:-]{0,191}$")
_PATH_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_ETAG_RE = re.compile(r'^"[^"\r\n]+"$|^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$')
_ATTACHMENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,191}$")
_OFFER_PDF_PATH_RE = re.compile(
    r"^/8020/Vorgänge/(?P<year>[0-9]{4})/(?P<case>V-(?P=year)[0-9]{4}-[A-Z0-9]{4,12})/"
    r"Dokumente/Angebot-(?P=case)\.pdf$"
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REGISTER_CSV_SCHEMAS = {
    "/8020/Buchhaltung/2026/belege.csv": (
        "beleg_id", "richtung", "quelle_typ", "quelle_id", "datei_id", "datei_hash",
        "belegnummer", "belegdatum", "faellig_am", "partner", "betrag_netto", "steuersatz",
        "steuerbetrag", "betrag_brutto", "waehrung", "verarbeitung", "zahlungsstatus",
        "hinweis", "korrigiert_von", "korrigiert_am", "aktualisiert_am",
    ),
    "/8020/Buchhaltung/2026/transaktionen.csv": (
        "transaktion_id", "quelle_typ", "quelle_id", "konto_ref", "buchungsdatum", "wertstellung",
        "richtung", "betrag", "waehrung", "gegenpartei", "gegenkonto", "end_to_end_id",
        "verwendungszweck", "status", "aktualisiert_am",
    ),
    "/8020/Buchhaltung/2026/zuordnungen.csv": (
        "beleg_id", "transaktion_id", "zugeordneter_betrag", "waehrung", "status",
        "begruendung", "entschieden_von", "entschieden_am", "aktualisiert_am",
    ),
}


def _validate_register_csv(path: str, content: str) -> None:
    expected = _REGISTER_CSV_SCHEMAS.get(path)
    if expected is None:
        return
    try:
        rows = list(csv.reader(io.StringIO(content, newline=""), delimiter=";"))
    except csv.Error as exc:
        raise AdapterError("invalid_business_artifact", "The register CSV is malformed", status_code=409) from exc
    if not rows or tuple(rows[0]) != expected or any(len(row) != len(expected) for row in rows[1:] if row):
        raise AdapterError(
            "invalid_business_artifact",
            f"The register must use the exact {len(expected)}-column schema on every row",
            status_code=409,
        )


class AdapterError(Exception):
    """A safe, structured failure that can cross the internal API boundary."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


@dataclasses.dataclass(frozen=True)
class Operation:
    handler: str
    allowed: frozenset[str]
    required: frozenset[str] = frozenset()
    capability: str | None = None


OPERATIONS: dict[str, Operation] = {
    "nc_file_find": Operation(
        "file_find", frozenset({"path", "query", "limit", "file_id"}), capability="files"
    ),
    "nc_file_read": Operation(
        "file_read", frozenset({"path", "file_id", "max_bytes"}), capability="files"
    ),
    "nc_file_write": Operation(
        "file_write",
        frozenset({"path", "content", "if_match", "if_none_match", "content_type"}),
        frozenset({"path", "content"}),
        "files",
    ),
    "nc_file_move": Operation(
        "file_move",
        frozenset({"file_id", "target_path", "if_match"}),
        frozenset({"file_id", "target_path", "if_match"}),
        "files",
    ),
    "nc_mail_find": Operation(
        "mail_find",
        frozenset({"account_id", "mailbox_id", "message_id", "query", "limit"}),
        capability="mail",
    ),
    "nc_mail_get": Operation(
        "mail_get", frozenset({"message_ref", "include_body", "include_thread", "include_source", "attachment_id"}),
        frozenset({"message_ref"}), "mail"
    ),
    "nc_mail_attachment_save": Operation(
        "mail_attachment_save",
        frozenset({"message_ref", "attachment_id", "target_directory", "filename"}),
        frozenset({"message_ref", "attachment_id", "target_directory", "filename"}),
        "mail",
    ),
    "nc_mail_draft": Operation(
        "mail_draft",
        frozenset(
            {
                "draft_id", "account_id", "subject", "body_plain", "to", "cc", "bcc",
                "attachment_file_ids", "in_reply_to_message_id",
            }
        ),
        frozenset({"account_id", "subject", "body_plain", "to"}),
        "mail_draft",
    ),
    "nc_contact_upsert": Operation(
        "contact_upsert",
        frozenset({"uid", "addressbook", "display_name", "given_name", "family_name", "email", "phone", "organization", "street", "postal_code", "city", "country", "if_match"}),
        frozenset({"uid", "display_name"}),
        "contacts",
    ),
    "nc_calendar_upsert": Operation(
        "calendar_upsert",
        frozenset({"uid", "calendar", "summary", "description", "start", "end", "timezone", "location", "reminder_minutes", "if_match"}),
        frozenset({"uid", "summary", "start", "end"}),
        "calendar",
    ),
    "nc_deck_card_upsert": Operation(
        "deck_card_upsert",
        frozenset({"case_id", "card_id", "title", "description", "state", "due_at"}),
        frozenset({"case_id", "title", "state"}),
        "deck",
    ),
    "nc_notify": Operation(
        "notify", frozenset({"kind", "subject", "message", "native_target"}),
        frozenset({"kind", "subject", "message"}), "notifications"
    ),
}

# Renderer-only persistence seams are authenticated and actor-bound through the
# same adapter, but intentionally have no model-facing tool schema.  This keeps
# binary PDF materialization inside Nextcloud's Files authority without giving
# the model a generic base64 upload primitive.
PRIVATE_OPERATIONS: dict[str, Operation] = {
    "nc_offer_pdf_write": Operation(
        "offer_pdf_write",
        frozenset({"path", "content_base64", "sha256"}),
        frozenset({"path", "content_base64", "sha256"}),
        "files",
    ),
}


def _require_type(value: Any, expected: type | tuple[type, ...], field: str) -> Any:
    if expected is int and isinstance(value, bool):
        raise AdapterError("invalid_arguments", f"{field} must be an integer")
    if not isinstance(value, expected):
        names = expected.__name__ if isinstance(expected, type) else "/".join(t.__name__ for t in expected)
        raise AdapterError("invalid_arguments", f"{field} must be {names}")
    return value


def _optional_int(args: dict[str, Any], name: str) -> int | None:
    value = args.get(name)
    if value is None:
        return None
    _require_type(value, int, name)
    if value < 0:
        raise AdapterError("invalid_arguments", f"{name} must not be negative")
    return value


def _safe_path(value: Any, field: str = "path") -> str:
    value = _require_type(value, str, field).strip()
    if not value or _PATH_CONTROL_RE.search(value) or "\\" in value:
        raise AdapterError("invalid_arguments", f"{field} is invalid")
    parts = value.removeprefix("/").split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise AdapterError("invalid_arguments", f"{field} must be an actor-relative file path")
    return "/" + "/".join(parts)


def _stable_uid(value: Any) -> str:
    value = _require_type(value, str, "uid").strip()
    if not _UID_RE.fullmatch(value):
        raise AdapterError("invalid_arguments", "uid is invalid")
    return value


def _etag(value: Any) -> str:
    value = _require_type(value, str, "etag").strip()
    if not _ETAG_RE.fullmatch(value):
        raise AdapterError("invalid_arguments", "etag is invalid")
    return value


def _escape_text(value: Any, field: str, *, maximum: int = 10000) -> str:
    value = _require_type(value, str, field)
    if len(value) > maximum or "\x00" in value:
        raise AdapterError("invalid_arguments", f"{field} is invalid")
    return value.replace("\\", "\\\\").replace("\r\n", "\\n").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _parse_datetime(value: Any, field: str) -> datetime:
    value = _require_type(value, str, field).strip()
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AdapterError("invalid_arguments", f"{field} must be ISO-8601") from exc
    if result.tzinfo is None:
        raise AdapterError("invalid_arguments", f"{field} must include a timezone")
    return result


def _ical_datetime(value: datetime) -> str:
    utc = value.astimezone(timezone.utc).replace(microsecond=0)
    return utc.strftime("%Y%m%dT%H%M%SZ")


def _node(node: Any) -> dict[str, Any]:
    info = getattr(node, "info", None)
    permissions = getattr(info, "permissions", "") if info is not None else ""
    return {
        "file_id": str(getattr(node, "file_id", "")),
        "path": str(getattr(node, "user_path", getattr(node, "full_path", ""))),
        "name": str(getattr(node, "name", "")),
        "etag": str(getattr(node, "etag", "")),
        "is_directory": bool(getattr(node, "is_dir", False)),
        "permissions": str(permissions or ""),
        "size": getattr(info, "content_length", None) if info is not None else None,
        "mime_type": getattr(info, "content_type", None) if info is not None else None,
        "link": f"/index.php/f/{getattr(node, 'file_id', '')}" if getattr(node, "file_id", "") else "/index.php/apps/files/",
    }


def _ocs_data(value: Any) -> Any:
    if isinstance(value, dict) and isinstance(value.get("ocs"), dict):
        return value["ocs"].get("data")
    return value


def _response_data(value: Any) -> Any:
    if isinstance(value, dict) and value.get("status") == "success" and "data" in value:
        return value["data"]
    return _ocs_data(value)


class NextcloudSemanticAdapter:
    def __init__(self, nc: Any, actor_uid: str) -> None:
        self.nc = nc
        self.actor_uid = actor_uid
        self._caps: dict[str, Any] | None = None

    async def close(self) -> None:
        """Release both nc_py_api HTTP pools owned by this adapter.

        ``AsyncNextcloudApp`` does not currently expose a public close method,
        while each instance creates two niquests sessions.  The ExApp creates
        one actor-bound client per request, so leaving either pool open
        eventually exhausts the process file-descriptor limit.
        """
        session = getattr(self.nc, "_session", None)
        closed: set[int] = set()
        for name in ("adapter", "adapter_dav"):
            client = getattr(session, name, None)
            if client is None or id(client) in closed:
                continue
            closed.add(id(client))
            close = getattr(client, "close", None)
            if close is not None:
                await close()

    async def dispatch(self, operation_name: str, arguments: Any) -> dict[str, Any]:
        operations = {**OPERATIONS, **PRIVATE_OPERATIONS}
        if operation_name not in operations:
            raise AdapterError("unknown_operation", "Unknown semantic Nextcloud operation", status_code=404)
        if not isinstance(arguments, dict):
            raise AdapterError("invalid_arguments", "arguments must be an object")
        operation = operations[operation_name]
        unknown = sorted(set(arguments) - operation.allowed)
        missing = sorted(operation.required - set(arguments))
        if unknown or missing:
            raise AdapterError(
                "invalid_arguments",
                "Arguments do not match the operation schema",
                details={"unknown": unknown, "missing": missing},
            )
        if operation.capability:
            capabilities = await self.capabilities({})
            if not capabilities["capabilities"].get(operation.capability, {}).get("available", False):
                raise AdapterError(
                    "capability_unavailable",
                    f"Nextcloud capability {operation.capability} is unavailable",
                    status_code=409,
                )
        handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] = getattr(self, operation.handler)
        return await handler(arguments)

    async def _app_info(self, app_id: str) -> tuple[bool, str | None]:
        enabled = bool(await self.nc.apps.is_enabled(app_id))
        version = os.getenv("NEXTCLOUD_8020_MAIL_VERSION", MAIL_DRAFT_VERSION).strip() if app_id == "mail" else None
        return enabled, version or None

    async def _file_by_path_or_none(self, path: str) -> Any | None:
        """Resolve a path while preserving nc-py-api's 404-as-absence semantics."""
        try:
            return await self.nc.files.by_path(path)
        except NextcloudException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def _attachment_file(self, node: Any) -> dict[str, Any]:
        size = getattr(getattr(node, "info", None), "content_length", None)
        if isinstance(size, int) and size > 25 * 1024 * 1024:
            raise AdapterError(
                "attachment_too_large",
                "The saved attachment exceeds the 25 MiB verification limit",
                status_code=409,
            )
        content = await self.nc.files.download(node)
        if len(content) > 25 * 1024 * 1024:
            raise AdapterError(
                "attachment_too_large",
                "The saved attachment exceeds the 25 MiB verification limit",
                status_code=409,
            )
        result = _node(node)
        result["sha256"] = hashlib.sha256(content).hexdigest()
        return result

    async def capabilities(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._caps is not None:
            return self._caps
        info: dict[str, tuple[bool, str | None]] = {}
        for app_id in ("files", "mail", "contacts", "calendar", "deck", "notifications"):
            info[app_id] = await self._app_info(app_id)
        mail_enabled, mail_version = info["mail"]
        caps = {
            app_id: {"available": enabled, "version": version}
            for app_id, (enabled, version) in info.items()
        }
        caps["mail_draft"] = {
            "available": mail_enabled and mail_version == MAIL_DRAFT_VERSION,
            "version": mail_version,
            "required_version": MAIL_DRAFT_VERSION,
        }
        caps["deck"]["board_id"] = DECK_BOARD_ID
        caps["deck"]["stack_ids"] = sorted(DECK_STACK_IDS)
        self._caps = {"capabilities": caps}
        return self._caps

    async def file_find(self, args: dict[str, Any]) -> dict[str, Any]:
        file_id = args.get("file_id")
        if file_id is not None:
            if not isinstance(file_id, (str, int)) or isinstance(file_id, bool):
                raise AdapterError("invalid_arguments", "file_id must be a string or integer")
            node = await self.nc.files.by_id(file_id)
            return {"files": [_node(node)] if node is not None else []}
        path = _safe_path(args.get("path", "/")) if args.get("path", "/") != "/" else "/"
        limit = args.get("limit", 25)
        _require_type(limit, int, "limit")
        if not 1 <= limit <= 100:
            raise AdapterError("invalid_arguments", "limit must be between 1 and 100")
        query = args.get("query")
        if query is not None:
            query = _require_type(query, str, "query").strip()
            if not query or len(query) > 200:
                raise AdapterError("invalid_arguments", "query is invalid")
            nodes = await self.nc.files.find(["like", "name", f"%{query}%"], path)
        else:
            selected = await self._file_by_path_or_none(path)
            if selected is not None and not bool(getattr(selected, "is_dir", False)):
                return {"files": [_node(selected)]}
            if selected is None:
                return {"files": []}
            nodes = await self.nc.files.listdir(path, depth=1, exclude_self=True)
        return {"files": [_node(node) for node in nodes[:limit]]}

    async def _resolve_file(self, args: dict[str, Any]) -> Any:
        if args.get("file_id") is not None:
            file_id = args["file_id"]
            if not isinstance(file_id, (str, int)) or isinstance(file_id, bool):
                raise AdapterError("invalid_arguments", "file_id must be a string or integer")
            node = await self.nc.files.by_id(file_id)
        elif args.get("path") is not None:
            node = await self._file_by_path_or_none(_safe_path(args["path"]))
        else:
            raise AdapterError("invalid_arguments", "path or file_id is required")
        if node is None:
            raise AdapterError("not_found", "File was not found", status_code=404)
        return node

    async def file_read(self, args: dict[str, Any]) -> dict[str, Any]:
        node = await self._resolve_file(args)
        if bool(getattr(node, "is_dir", False)):
            raise AdapterError("not_a_file", "The selected resource is a directory")
        content = await self.nc.files.download(node)
        max_bytes = args.get("max_bytes", 1024 * 1024)
        _require_type(max_bytes, int, "max_bytes")
        if not 1 <= max_bytes <= 10 * 1024 * 1024:
            raise AdapterError("invalid_arguments", "max_bytes must be between 1 and 10485760")
        # The committed Hermes client rejects responses over 2 MiB.  Base64
        # expands data, so keep one semantic response safely below that limit
        # even when the model-facing schema requests a larger upper bound.
        effective_max_bytes = min(max_bytes, 1024 * 1024)
        bounded = content[:effective_max_bytes]
        result = {
            "file": _node(node),
            "content_base64": base64.b64encode(bounded).decode("ascii"),
            "content_bytes": len(bounded),
            "max_bytes_applied": effective_max_bytes,
            "truncated": len(content) > effective_max_bytes,
        }
        try:
            result["content_text"] = bounded.decode("utf-8")
        except UnicodeDecodeError:
            pass
        return result

    async def _dav_request(
        self, method: str, path: str, *, content: bytes | str, headers: dict[str, str]
    ) -> Any:
        self.nc._session.init_adapter_dav()
        response = await self.nc._session.adapter_dav.request(
            method, quote(path, safe="/"), data=content, headers=headers, allow_redirects=False
        )
        if response.status_code == 412:
            raise AdapterError("etag_conflict", "The resource changed; refresh and retry", status_code=409)
        if response.status_code not in {200, 201, 204}:
            if response.status_code in {401, 403}:
                raise AdapterError("permission_denied", "Nextcloud denied this operation", status_code=403)
            if response.status_code == 404:
                raise AdapterError("not_found", "The target collection was not found", status_code=404)
            raise AdapterError("nextcloud_error", "Nextcloud rejected the operation", status_code=502)
        return response

    async def file_write(self, args: dict[str, Any]) -> dict[str, Any]:
        path = _safe_path(args["path"])
        content = _require_type(args["content"], str, "content")
        _validate_register_csv(path, content)
        if len(content.encode("utf-8")) > 10 * 1024 * 1024:
            raise AdapterError("invalid_arguments", "content exceeds the 10 MiB adapter limit")
        if_match = args.get("if_match")
        if_none_match = args.get("if_none_match", False)
        _require_type(if_none_match, bool, "if_none_match")
        if (if_match is None) == (if_none_match is False):
            raise AdapterError(
                "invalid_arguments", "Use if_none_match=true for create or if_match for update"
            )
        create = if_none_match
        content_type = args.get("content_type", "text/plain")
        if content_type not in {"text/markdown", "text/csv", "text/plain", "application/json"}:
            raise AdapterError("invalid_arguments", "content_type is not allowed")
        headers = {
            "If-None-Match" if create else "If-Match": "*" if create else _etag(if_match),
            "Content-Type": content_type,
        }
        user = await self.nc._session.user
        if create:
            await self._ensure_parent_directories(path, user)
        dav_path = f"files/{user}/{path.removeprefix('/')}"
        await self._dav_request("PUT", dav_path, content=content, headers=headers)
        node = await self._file_by_path_or_none(path)
        if node is None:
            raise AdapterError("nextcloud_error", "Nextcloud wrote the file but metadata is unavailable", status_code=502)
        return {"file": _node(node), "created": create}

    async def offer_pdf_write(self, args: dict[str, Any]) -> dict[str, Any]:
        """Idempotently materialize one renderer-produced canonical offer PDF."""
        path = _safe_path(args["path"])
        if _OFFER_PDF_PATH_RE.fullmatch(path) is None:
            raise AdapterError("invalid_target", "Offer PDF path is not canonical")
        expected_sha256 = _require_type(args["sha256"], str, "sha256")
        if _SHA256_RE.fullmatch(expected_sha256) is None:
            raise AdapterError("invalid_arguments", "sha256 is invalid")
        encoded = _require_type(args["content_base64"], str, "content_base64")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise AdapterError("invalid_arguments", "content_base64 is invalid") from exc
        if not content or len(content) > 10 * 1024 * 1024:
            raise AdapterError("invalid_arguments", "Offer PDF exceeds the 10 MiB adapter limit")
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
            raise AdapterError("invalid_document", "Offer PDF is structurally invalid")
        if hashlib.sha256(content).hexdigest() != expected_sha256:
            raise AdapterError("invalid_document", "Offer PDF digest does not match")

        existing = await self._file_by_path_or_none(path)
        if existing is not None:
            if bool(getattr(existing, "is_dir", False)):
                raise AdapterError("invalid_target", "Offer PDF target is a directory", status_code=409)
            current = await self.nc.files.download(existing)
            if hashlib.sha256(current).hexdigest() == expected_sha256:
                result = _node(existing)
                result["sha256"] = expected_sha256
                return {"file": result, "status": "unchanged"}
            headers = {"If-Match": _etag(str(getattr(existing, "etag", ""))), "Content-Type": "application/pdf"}
            status = "updated"
        else:
            user = await self.nc._session.user
            await self._ensure_parent_directories(path, user)
            headers = {"If-None-Match": "*", "Content-Type": "application/pdf"}
            status = "created"

        user = await self.nc._session.user
        dav_path = f"files/{user}/{path.removeprefix('/')}"
        await self._dav_request("PUT", dav_path, content=content, headers=headers)
        node = await self._file_by_path_or_none(path)
        if node is None:
            raise AdapterError("nextcloud_error", "Nextcloud wrote the PDF but metadata is unavailable", status_code=502)
        persisted = await self.nc.files.download(node)
        if hashlib.sha256(persisted).hexdigest() != expected_sha256:
            raise AdapterError("nextcloud_error", "Persisted offer PDF verification failed", status_code=502)
        result = _node(node)
        result["sha256"] = expected_sha256
        return {"file": result, "status": status}

    async def _ensure_parent_directories(self, path: str, user: str) -> None:
        parts = path.removeprefix("/").split("/")[:-1]
        for index in range(1, len(parts) + 1):
            current = "/" + "/".join(parts[:index])
            existing = await self._file_by_path_or_none(current)
            if existing is not None:
                if not bool(getattr(existing, "is_dir", False)):
                    raise AdapterError("invalid_target", "a parent path is not a directory", status_code=409)
                continue
            self.nc._session.init_adapter_dav()
            response = await self.nc._session.adapter_dav.request(
                "MKCOL",
                quote(f"files/{user}/{current.removeprefix('/')}", safe="/"),
                data=b"",
                headers={},
                allow_redirects=False,
            )
            if response.status_code not in {201, 405}:
                if response.status_code in {401, 403}:
                    raise AdapterError("permission_denied", "Nextcloud denied folder creation", status_code=403)
                raise AdapterError("nextcloud_error", "Nextcloud rejected folder creation", status_code=502)

    async def file_move(self, args: dict[str, Any]) -> dict[str, Any]:
        file_id = _require_type(args["file_id"], str, "file_id")
        source = await self.nc.files.by_id(file_id)
        if source is None or bool(getattr(source, "is_dir", False)):
            raise AdapterError("not_found", "The source file was not found", status_code=404)
        if str(getattr(source, "etag", "")) != _etag(args["if_match"]):
            raise AdapterError("etag_conflict", "The resource changed; refresh and retry", status_code=409)
        target_path = _safe_path(args["target_path"], "target_path")
        if await self._file_by_path_or_none(target_path) is not None:
            raise AdapterError("target_exists", "The canonical target already exists", status_code=409)
        user = await self.nc._session.user
        await self._ensure_parent_directories(target_path, user)
        source_path = _safe_path(getattr(source, "user_path", ""), "source_path")
        nextcloud_url = os.environ.get("NEXTCLOUD_URL", "").rstrip("/")
        if not nextcloud_url:
            raise AdapterError("adapter_not_configured", "Nextcloud URL is unavailable", status_code=503)
        destination = (
            nextcloud_url
            + "/remote.php/dav/"
            + quote(f"files/{user}/{target_path.removeprefix('/')}", safe="/")
        )
        await self._dav_request(
            "MOVE",
            f"files/{user}/{source_path.removeprefix('/')}",
            content=b"",
            headers={"Destination": destination, "Overwrite": "F", "If-Match": _etag(args["if_match"])},
        )
        moved = await self._file_by_path_or_none(target_path)
        if moved is None or str(getattr(moved, "file_id", "")) != file_id:
            raise AdapterError("nextcloud_error", "Nextcloud moved the file but stable identity was not preserved", status_code=502)
        return {"file": _node(moved), "source_path": source_path, "moved": True}

    async def mail_find(self, args: dict[str, Any]) -> dict[str, Any]:
        account_id = _optional_int(args, "account_id")
        mailbox_id = _optional_int(args, "mailbox_id")
        if mailbox_id is not None and account_id is None:
            raise AdapterError("invalid_arguments", "account_id is required with mailbox_id")
        if account_id is None:
            kind = "accounts"
            data = await self.nc.ocs("GET", "/ocs/v2.php/apps/mail/account/list")
        elif mailbox_id is None:
            kind = "mailboxes"
            data = await self.nc.ocs("GET", "/ocs/v2.php/apps/mail/ocs/mailboxes", params={"accountId": account_id})
        else:
            kind = "messages"
            limit = args.get("limit", 20)
            _require_type(limit, int, "limit")
            if not 1 <= limit <= 100:
                raise AdapterError("invalid_arguments", "limit must be between 1 and 100")
            params: dict[str, Any] = {"limit": limit, "view": "singleton"}
            if "query" in args:
                params["filter"] = _require_type(args["query"], str, "query")
            data = await self.nc.ocs(
                "GET", f"/ocs/v2.php/apps/mail/ocs/mailboxes/{mailbox_id}/messages", params=params
            )
            if isinstance(data, list):
                message_id = args.get("message_id")
                if message_id is not None:
                    message_id = _require_type(message_id, str, "message_id")
                    data = [item for item in data if isinstance(item, dict) and item.get("messageId") == message_id]
                for item in data:
                    if isinstance(item, dict) and isinstance(item.get("databaseId"), int):
                        item.setdefault("message_ref", f"mail:{item['databaseId']}")
        return {kind: data}

    async def mail_get(self, args: dict[str, Any]) -> dict[str, Any]:
        message_ref = _require_type(args["message_ref"], str, "message_ref")
        match = re.fullmatch(r"mail:([1-9][0-9]*)", message_ref)
        if match is None:
            raise AdapterError("invalid_arguments", "message_ref must be a reference returned by nc_mail_find")
        message_id = int(match.group(1))
        base = f"/ocs/v2.php/apps/mail/message/{message_id}"
        for flag in ("include_body", "include_thread", "include_source"):
            if flag in args:
                _require_type(args[flag], bool, flag)
        result: dict[str, Any] = {"message_ref": message_ref, "message_id": message_id}
        if args.get("include_body", True) or args.get("include_thread", False):
            result["message"] = await self.nc.ocs("GET", base)
        if args.get("include_source", False):
            result["source"] = await self.nc.ocs("GET", f"{base}/raw")
        if "attachment_id" in args:
            attachment_id = args.get("attachment_id")
            if not isinstance(attachment_id, str) or not _ATTACHMENT_ID_RE.fullmatch(attachment_id):
                raise AdapterError("invalid_arguments", "attachment_id is invalid")
            # Mail streams attachment bytes from this route; it is not an OCS
            # JSON response.  Reading it through ``nc.ocs`` attempts JSON
            # decoding and turns every valid attachment into a 502.
            self.nc._session.init_adapter()
            response = await self.nc._session.adapter.request(
                "GET",
                f"/index.php/apps/mail/api/messages/{message_id}/attachment/"
                f"{quote(attachment_id, safe='')}",
                headers={"OCS-APIRequest": "true", "Accept": "application/octet-stream"},
                allow_redirects=False,
            )
            if response.status_code != 200:
                if response.status_code in {401, 403}:
                    raise AdapterError(
                        "permission_denied",
                        "Nextcloud denied attachment reading",
                        status_code=403,
                    )
                if response.status_code == 404:
                    raise AdapterError(
                        "source_not_found",
                        "The native Mail attachment is unavailable",
                        status_code=404,
                    )
                raise AdapterError(
                    "nextcloud_error",
                    "Nextcloud could not read the Mail attachment",
                    status_code=502,
                )
            content = bytes(response.content)
            if len(content) > 25 * 1024 * 1024:
                raise AdapterError(
                    "attachment_too_large",
                    "The Mail attachment exceeds the 25 MiB verification limit",
                    status_code=409,
                )
            result["attachment"] = {
                "id": attachment_id,
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        return result

    async def inbox_message_id(self, message_id: int) -> str | None:
        """Verify that an exact native Mail database row belongs to Inbox.

        This is an ExApp source-authentication helper, deliberately absent from
        ``OPERATIONS``: models must not be able to turn mailbox placement into
        a claim.  Nextcloud Mail emits the same new-message event for Inbox and
        Sent copies, while the event payload itself carries no mailbox id.
        Therefore we resolve the signed actor's native accounts/mailboxes and
        compare the exact database id with the newest Inbox rows.
        """
        if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id < 1:
            raise AdapterError("invalid_arguments", "message_id must be a positive integer")

        message = await self.nc.ocs(
            "GET", f"/ocs/v2.php/apps/mail/message/{message_id}"
        )
        if not isinstance(message, dict) or message.get("id", message.get("databaseId")) != message_id:
            raise AdapterError(
                "source_not_found", "The native Mail message is unavailable", status_code=404
            )
        stable_message_id = message.get("messageId")
        if (
            not isinstance(stable_message_id, str)
            or not stable_message_id.strip()
            or len(stable_message_id) > 998
            or any(ord(char) < 32 for char in stable_message_id)
        ):
            raise AdapterError(
                "source_lookup_failed", "Mail did not expose a stable Message-ID", status_code=502
            )

        accounts = await self.nc.ocs("GET", "/ocs/v2.php/apps/mail/account/list")
        if not isinstance(accounts, list):
            raise AdapterError(
                "source_lookup_failed", "Mail returned an invalid account list", status_code=502
            )
        inbox_count = 0
        for account in accounts:
            if not isinstance(account, dict) or not isinstance(account.get("id"), int):
                continue
            mailboxes = await self.nc.ocs(
                "GET",
                "/ocs/v2.php/apps/mail/ocs/mailboxes",
                params={"accountId": account["id"]},
            )
            if not isinstance(mailboxes, list):
                raise AdapterError(
                    "source_lookup_failed", "Mail returned an invalid mailbox list", status_code=502
                )
            for mailbox in mailboxes:
                if not isinstance(mailbox, dict) or not isinstance(mailbox.get("databaseId"), int):
                    continue
                roles = {
                    str(role).lower()
                    for role in (
                        mailbox.get("specialRole"),
                        *(mailbox.get("specialUse") or []),
                    )
                    if role
                }
                if "inbox" not in roles:
                    continue
                inbox_count += 1
                messages = await self.nc.ocs(
                    "GET",
                    f"/ocs/v2.php/apps/mail/ocs/mailboxes/{mailbox['databaseId']}/messages",
                    params={"limit": 100, "view": "singleton"},
                )
                if not isinstance(messages, list):
                    raise AdapterError(
                        "source_lookup_failed", "Mail returned an invalid Inbox listing", status_code=502
                    )
                if any(
                    isinstance(item, dict) and item.get("databaseId") == message_id
                    for item in messages
                ):
                    return stable_message_id
        if inbox_count == 0:
            raise AdapterError(
                "source_lookup_failed", "Mail did not expose a native Inbox", status_code=502
            )
        return None

    async def sent_message_ref(self, account_id: int, message_id: str) -> str | None:
        """Resolve an SMTP-accepted message to its native Mail Sent row.

        ``MessageSentEvent`` is dispatched before Mail's send chain copies the
        raw message to IMAP Sent and before that mailbox is synchronized into
        Nextcloud's message cache. The ExApp retries this actor-bound helper at
        the source boundary so Hermes receives a stable native authority.
        """
        if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id < 1:
            raise AdapterError("invalid_arguments", "account_id must be a positive integer")
        if (
            not isinstance(message_id, str)
            or not message_id
            or len(message_id) > 998
            or any(ord(char) < 32 or ord(char) == 127 for char in message_id)
        ):
            raise AdapterError("invalid_arguments", "message_id is invalid")

        mailboxes = await self.nc.ocs(
            "GET",
            "/ocs/v2.php/apps/mail/ocs/mailboxes",
            params={"accountId": account_id},
        )
        sent = [] if not isinstance(mailboxes, list) else [
            mailbox for mailbox in mailboxes
            if isinstance(mailbox, dict)
            and isinstance(mailbox.get("databaseId"), int)
            and "sent" in {
                str(role).lower()
                for role in (
                    mailbox.get("specialRole"),
                    *(mailbox.get("specialUse") or []),
                )
                if role
            }
        ]
        if len(sent) != 1:
            raise AdapterError(
                "source_lookup_failed",
                "Mail did not expose exactly one native Sent mailbox",
                status_code=502,
            )
        mailbox_id = sent[0]["databaseId"]

        # Copy-to-Sent and cache synchronization are both native Mail work. A
        # concurrent sync returns 409; the cached listing remains authoritative
        # and the caller performs a bounded retry.
        self.nc._session.init_adapter()
        response = await self.nc._session.adapter.request(
            "POST",
            f"/index.php/apps/mail/api/mailboxes/{mailbox_id}/sync",
            json={},
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
            allow_redirects=False,
        )
        if response.status_code not in {200, 409}:
            raise AdapterError(
                "source_lookup_failed",
                "Mail could not synchronize the native Sent mailbox",
                status_code=502,
            )

        messages = await self.nc.ocs(
            "GET",
            f"/ocs/v2.php/apps/mail/ocs/mailboxes/{mailbox_id}/messages",
            params={"limit": 100, "view": "singleton"},
        )
        matches = [] if not isinstance(messages, list) else [
            item for item in messages
            if isinstance(item, dict)
            and isinstance(item.get("databaseId"), int)
            and item.get("messageId") == message_id
        ]
        stable_ids = {item["databaseId"] for item in matches}
        if len(stable_ids) > 1:
            raise AdapterError(
                "source_lookup_failed",
                "Mail exposed more than one Sent row for the Message-ID",
                status_code=409,
            )
        if not stable_ids:
            return None
        return f"mail:{stable_ids.pop()}"

    async def mail_attachment_save(self, args: dict[str, Any]) -> dict[str, Any]:
        message_ref = _require_type(args["message_ref"], str, "message_ref")
        match = re.fullmatch(r"mail:([1-9][0-9]*)", message_ref)
        if match is None:
            raise AdapterError("invalid_arguments", "message_ref must be a reference returned by nc_mail_find")
        attachment_id = _require_type(args["attachment_id"], str, "attachment_id")
        if not _ATTACHMENT_ID_RE.fullmatch(attachment_id):
            raise AdapterError("invalid_arguments", "attachment_id is invalid")
        target_directory = _safe_path(args["target_directory"], "target_directory")
        if not re.fullmatch(
            r"/8020/Vorgänge/[0-9]{4}/V-[0-9]{8}-[A-Z0-9]{4,12}/Dokumente",
            target_directory,
        ):
            raise AdapterError("invalid_arguments", "target_directory is not a canonical case document folder")
        filename = _require_type(args["filename"], str, "filename").strip()
        if (
            not filename
            or len(filename) > 255
            or filename in {".", ".."}
            or "/" in filename
            or "\\" in filename
        ):
            raise AdapterError("invalid_arguments", "filename must be one safe basename")
        target = target_directory.rstrip("/") + "/" + filename
        existing = await self._file_by_path_or_none(target)
        if existing is not None:
            if bool(getattr(existing, "is_dir", False)):
                raise AdapterError("invalid_target", "the attachment target is a directory", status_code=409)
            return {"file": await self._attachment_file(existing), "created": False}
        directory = await self._file_by_path_or_none(target_directory)
        if directory is None:
            user = await self.nc._session.user
            # Attachment-save is the only semantic operation allowed to
            # materialize this closed, canonical case collection. Requiring a
            # separate mkdir tool would widen the model surface solely for an
            # implementation detail of this operation.
            await self._ensure_parent_directories(
                target_directory + "/.attachment-target",
                user,
            )
            directory = await self._file_by_path_or_none(target_directory)
        if directory is None or not bool(getattr(directory, "is_dir", False)):
            raise AdapterError("invalid_target", "the case document directory is unavailable", status_code=404)
        save_path = (
            f"/index.php/apps/mail/api/messages/{match.group(1)}/attachment/"
            f"{quote(attachment_id, safe='')}"
        )
        self.nc._session.init_adapter()
        response = await self.nc._session.adapter.request(
            "POST",
            save_path,
            json={"targetPath": target_directory},
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
            allow_redirects=False,
        )
        if response.status_code not in {200, 201, 202, 204}:
            if response.status_code in {401, 403}:
                raise AdapterError(
                    "permission_denied",
                    "Nextcloud denied attachment saving",
                    status_code=403,
                )
            raise AdapterError(
                "mail_attachment_save_failed",
                "Mail rejected attachment saving",
                status_code=502,
            )
        saved = await self._file_by_path_or_none(target)
        if saved is None or bool(getattr(saved, "is_dir", False)):
            raise AdapterError(
                "mail_attachment_save_failed",
                "Mail did not create the expected attachment file",
                status_code=502,
            )
        return {"file": await self._attachment_file(saved), "created": True}

    def _recipients(self, value: Any, field: str) -> list[dict[str, str]]:
        if value is None:
            return []
        _require_type(value, list, field)
        if len(value) > 100:
            raise AdapterError("invalid_arguments", f"{field} has too many recipients")
        result = []
        for item in value:
            if not isinstance(item, dict) or set(item) - {"name", "email"} or "email" not in item:
                raise AdapterError("invalid_arguments", f"{field} recipients must contain only name and email")
            email = _require_type(item["email"], str, f"{field}.email").strip()
            if parseaddr(email)[1] != email or "@" not in email or len(email) > 254:
                raise AdapterError("invalid_arguments", f"{field}.email is invalid")
            label = _require_type(item.get("name", ""), str, f"{field}.name")
            result.append({"label": label[:255], "email": email})
        return result

    async def _mail_version(self) -> str | None:
        capabilities = await self.capabilities({})
        return capabilities["capabilities"]["mail"]["version"]

    async def _drafts_mailbox_id(self, account_id: int) -> int:
        mailboxes = await self.nc.ocs(
            "GET",
            "/ocs/v2.php/apps/mail/ocs/mailboxes",
            params={"accountId": account_id},
        )
        candidates = [] if not isinstance(mailboxes, list) else [
            item for item in mailboxes
            if isinstance(item, dict)
            and isinstance(item.get("databaseId"), int)
            and "drafts" in {
                str(value).lower()
                for value in (
                    item.get("specialRole"),
                    *(item.get("specialUse") or []),
                )
                if value
            }
        ]
        if len(candidates) != 1:
            raise AdapterError(
                "mail_draft_parity_error",
                "Mail did not expose exactly one native Drafts mailbox",
                status_code=502,
            )
        return candidates[0]["databaseId"]

    async def _sync_mailbox(self, mailbox_id: int) -> list[dict[str, Any]]:
        self.nc._session.init_adapter()
        response = await self.nc._session.adapter.request(
            "POST",
            f"/index.php/apps/mail/api/mailboxes/{mailbox_id}/sync",
            json={},
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise AdapterError(
                "mail_draft_parity_error",
                "Mail could not synchronize the native Drafts mailbox",
                status_code=502,
            )
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise AdapterError(
                "mail_draft_parity_error",
                "Mail returned an incompatible Drafts sync response",
                status_code=502,
            ) from exc
        messages = payload.get("newMessages") if isinstance(payload, dict) else None
        return messages if isinstance(messages, list) else []

    @staticmethod
    def _matching_native_drafts(
        messages: list[Any],
        *,
        subject: str,
        recipients: list[dict[str, str]],
        attachment_names: set[str],
        updated_at: int,
    ) -> list[dict[str, Any]]:
        expected_recipients = {item["email"].lower() for item in recipients}
        matches = []
        for message in messages:
            if not isinstance(message, dict) or not isinstance(message.get("databaseId"), int):
                continue
            actual_recipients = {
                str(item.get("email", "")).lower()
                for item in (message.get("to") or [])
                if isinstance(item, dict)
            }
            actual_attachments = {
                str(item.get("fileName", ""))
                for item in (message.get("attachments") or [])
                if isinstance(item, dict)
            }
            flags = message.get("flags") or {}
            date_int = message.get("dateInt")
            if (
                message.get("subject") == subject
                and actual_recipients == expected_recipients
                and actual_attachments == attachment_names
                and isinstance(flags, dict)
                and flags.get("draft") is True
                and isinstance(date_int, int)
                and abs(date_int - updated_at) <= 5
            ):
                matches.append(message)
        return matches

    async def mail_draft(self, args: dict[str, Any]) -> dict[str, Any]:
        version = await self._mail_version()
        if version != MAIL_DRAFT_VERSION:
            raise AdapterError(
                "mail_draft_version_mismatch",
                "Mail draft compatibility is unavailable for this Mail version",
                status_code=409,
                details={"required_version": MAIL_DRAFT_VERSION, "actual_version": version},
            )
        account_id = _optional_int(args, "account_id")
        assert account_id is not None
        body_plain = _require_type(args["body_plain"], str, "body_plain")
        # Mail's IMAP draft reader requests numbered MIME sections.  A plain
        # single-part message triggers a GreenMail incompatibility for that
        # fetch shape, while Mail's normal HTML composer path produces a
        # standards-compliant multipart/alternative message (plain + HTML).
        # Keep the tool surface plain-text and encode it safely for that native
        # composer path so the resulting draft remains editable in Mail.
        body_html = "<div>" + html.escape(body_plain).replace("\n", "<br>\n") + "</div>"
        attachments: list[dict[str, str]] = []
        attachment_names: set[str] = set()
        attachment_ids = args.get("attachment_file_ids", [])
        _require_type(attachment_ids, list, "attachment_file_ids")
        if len(attachment_ids) > 10:
            raise AdapterError("invalid_arguments", "attachment_file_ids has too many values")
        for file_id in attachment_ids:
            if not isinstance(file_id, str) or not file_id:
                raise AdapterError("invalid_arguments", "attachment_file_ids must contain strings")
            node = await self.nc.files.by_id(file_id)
            if node is None or bool(getattr(node, "is_dir", False)):
                raise AdapterError("invalid_attachment", "The Nextcloud attachment file was not found", status_code=404)
            attachment_path = _safe_path(getattr(node, "user_path", ""), "attachment_path")
            attachments.append({"type": "cloud", "fileName": attachment_path})
            attachment_names.add(attachment_path.rsplit("/", 1)[-1])
        payload: dict[str, Any] = {
            "accountId": account_id,
            "subject": _require_type(args["subject"], str, "subject"),
            "bodyPlain": body_plain,
            "bodyHtml": body_html,
            "editorBody": body_html,
            "isHtml": True,
            "smimeSign": False,
            "smimeEncrypt": False,
            "to": self._recipients(args.get("to"), "to"),
            "cc": self._recipients(args.get("cc"), "cc"),
            "bcc": self._recipients(args.get("bcc"), "bcc"),
            "attachments": attachments,
            "aliasId": None,
            "inReplyToMessageId": args.get("in_reply_to_message_id"),
            "smimeCertificateId": None,
            "sendAt": None,
            "requestMdn": False,
            "isPgpMime": False,
        }
        if payload["inReplyToMessageId"] is not None:
            _require_type(payload["inReplyToMessageId"], str, "in_reply_to_message_id")
        draft_id = _optional_int(args, "draft_id")
        drafts_mailbox_id = await self._drafts_mailbox_id(account_id)
        method, path = "POST", "/index.php/apps/mail/api/drafts"
        if draft_id is not None:
            # Mail's create route accepts the previous native IMAP message ID
            # as ``draftId`` and replaces it through DraftMessageCreatedEvent.
            # The local composer row returned below is deleted after the move,
            # so exposing it as the durable draft identifier would be stale.
            payload["draftId"] = draft_id
        response = await self.nc.ocs(method, path, json=payload, response_type="json")
        data = _response_data(response)
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise AdapterError("mail_draft_parity_error", "Mail returned an incompatible draft response", status_code=502)
        returned_id = data["id"]
        # Mail first persists composer state as a LocalMessage.  That local row
        # is not visible in the native Drafts mailbox until Mail copies it to
        # IMAP.  Moving a draft is still reversible and does not send it; the
        # owner remains the only actor able to perform the external send.
        await self.nc.ocs(
            "POST",
            f"/index.php/apps/mail/api/drafts/move/{returned_id}",
            response_type="json",
        )
        synchronized = await self._sync_mailbox(drafts_mailbox_id)
        matches = self._matching_native_drafts(
            synchronized,
            subject=payload["subject"],
            recipients=payload["to"],
            attachment_names=attachment_names,
            updated_at=int(data.get("updatedAt", 0)),
        )
        if len(matches) != 1:
            cached = await self.nc.ocs(
                "GET",
                f"/ocs/v2.php/apps/mail/ocs/mailboxes/{drafts_mailbox_id}/messages",
                params={"limit": 100, "view": "singleton"},
            )
            matches = self._matching_native_drafts(
                cached if isinstance(cached, list) else [],
                subject=payload["subject"],
                recipients=payload["to"],
                attachment_names=attachment_names,
                updated_at=int(data.get("updatedAt", 0)),
            )
        if len(matches) != 1:
            raise AdapterError(
                "mail_draft_parity_error",
                "Mail did not materialize exactly one verifiable native draft",
                status_code=502,
            )
        native_draft = matches[0]
        return {
            "draft": native_draft,
            "draft_id": native_draft["databaseId"],
            "local_draft_id": returned_id,
            "created": draft_id is None,
            "synced_to_mailbox": True,
            "link": f"/index.php/apps/mail/box/{drafts_mailbox_id}",
        }

    async def contact_upsert(self, args: dict[str, Any]) -> dict[str, Any]:
        uid = _stable_uid(args["uid"])
        addressbook = args.get("addressbook", DEFAULT_ADDRESSBOOK)
        if addressbook != DEFAULT_ADDRESSBOOK:
            raise AdapterError("collection_scope_denied", "Only the configured contacts address book is allowed", status_code=403)
        lines = ["BEGIN:VCARD", "VERSION:4.0", f"UID:{_escape_text(uid, 'uid')}", f"FN:{_escape_text(args['display_name'], 'display_name')}"]
        given = _escape_text(args.get("given_name", ""), "given_name")
        family = _escape_text(args.get("family_name", ""), "family_name")
        if given or family:
            lines.append(f"N:{family};{given};;;")
        organization = args.get("organization")
        if organization is not None:
            lines.append(f"ORG:{_escape_text(organization, 'organization')}")
        if args.get("email") is not None:
            email = _require_type(args["email"], str, "email").strip()
            if parseaddr(email)[1] != email or "@" not in email:
                raise AdapterError("invalid_arguments", "email is invalid")
            lines.append(f"EMAIL:{_escape_text(email, 'email', maximum=254)}")
        if args.get("phone") is not None:
            lines.append(f"TEL:{_escape_text(args['phone'], 'phone', maximum=512)}")
        address_fields = [args.get(name, "") for name in ("street", "city", "postal_code", "country")]
        if any(address_fields):
            street, city, postal_code, country = [
                _escape_text(value, field)
                for value, field in zip(address_fields, ("street", "city", "postal_code", "country"))
            ]
            lines.append(f"ADR:;;{street};{city};;{postal_code};{country}")
        lines.extend(["END:VCARD", ""])
        headers = {"Content-Type": "text/vcard; charset=utf-8"}
        created = "if_match" not in args
        headers["If-None-Match" if created else "If-Match"] = "*" if created else _etag(args["if_match"])
        path = f"addressbooks/users/{self.actor_uid}/{DEFAULT_ADDRESSBOOK}/{uid}.vcf"
        response = await self._dav_request("PUT", path, content="\r\n".join(lines), headers=headers)
        etag = response.headers.get("etag", "")
        token = base64.b64encode(f"{uid}~{DEFAULT_ADDRESSBOOK}".encode()).decode()
        return {
            "uid": uid,
            "etag": etag,
            "created": created,
            "link": f"/index.php/apps/contacts/direct/contact/{quote(token, safe='')}",
        }

    async def calendar_upsert(self, args: dict[str, Any]) -> dict[str, Any]:
        uid = _stable_uid(args["uid"])
        calendar = args.get("calendar", DEFAULT_CALENDAR)
        if calendar != DEFAULT_CALENDAR:
            raise AdapterError("collection_scope_denied", "Only the configured personal calendar is allowed", status_code=403)
        path = f"calendars/{self.actor_uid}/{DEFAULT_CALENDAR}/{uid}.ics"
        # A stable UID is the operation's replay key.  If the canonical native
        # resource already exists and the caller did not present an ETag, keep
        # it exactly as the owner last edited it instead of overwriting it or
        # turning a harmless replay into a 412.  Explicit ETag updates retain
        # the normal optimistic-concurrency semantics below.
        if "if_match" not in args:
            self.nc._session.init_adapter_dav()
            existing = await self.nc._session.adapter_dav.request(
                "GET",
                quote(path, safe="/"),
                headers={"Accept": "text/calendar"},
                allow_redirects=False,
            )
            if existing.status_code == 200:
                content = getattr(existing, "content", b"")
                if isinstance(content, str):
                    content = content.encode("utf-8")
                expected_uid = f"UID:{uid}".encode("utf-8")
                if expected_uid not in bytes(content).replace(b"\r\n ", b""):
                    raise AdapterError(
                        "stable_identity_conflict",
                        "The canonical calendar resource has a different UID",
                        status_code=409,
                    )
                return {
                    "uid": uid,
                    "etag": existing.headers.get("etag", ""),
                    "created": False,
                    "preserved_owner_version": True,
                    "link": f"/index.php/apps/calendar/object/{quote(uid, safe='')}",
                }
            if existing.status_code != 404:
                if existing.status_code in {401, 403}:
                    raise AdapterError(
                        "permission_denied", "Nextcloud denied this operation", status_code=403
                    )
                raise AdapterError(
                    "nextcloud_error", "Nextcloud rejected the operation", status_code=502
                )

        starts_at = _parse_datetime(args["start"], "start")
        ends_at = _parse_datetime(args["end"], "end")
        if ends_at <= starts_at:
            raise AdapterError("invalid_arguments", "end must be after start")
        if "timezone" in args:
            timezone_name = _require_type(args["timezone"], str, "timezone").strip()
            if not timezone_name or len(timezone_name) > 64:
                raise AdapterError("invalid_arguments", "timezone is invalid")
        now = datetime.now(timezone.utc)
        lines = [
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//8020//Nextcloud Adapter//EN",
            "BEGIN:VEVENT", f"UID:{_escape_text(uid, 'uid')}",
            f"DTSTAMP:{_ical_datetime(now)}", f"DTSTART:{_ical_datetime(starts_at)}",
            f"DTEND:{_ical_datetime(ends_at)}", f"SUMMARY:{_escape_text(args['summary'], 'summary')}",
        ]
        for field, name in (("description", "DESCRIPTION"), ("location", "LOCATION")):
            if args.get(field) is not None:
                lines.append(f"{name}:{_escape_text(args[field], field)}")
        reminder = args.get("reminder_minutes")
        if reminder is not None:
            _require_type(reminder, int, "reminder_minutes")
            if not 0 <= reminder <= 10080:
                raise AdapterError("invalid_arguments", "reminder_minutes is invalid")
            lines.extend(["BEGIN:VALARM", "ACTION:DISPLAY", f"TRIGGER:-PT{reminder}M", "DESCRIPTION:8020 reminder", "END:VALARM"])
        lines.extend(["END:VEVENT", "END:VCALENDAR", ""])
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        created = "if_match" not in args
        headers["If-None-Match" if created else "If-Match"] = "*" if created else _etag(args["if_match"])
        response = await self._dav_request("PUT", path, content="\r\n".join(lines), headers=headers)
        return {
            "uid": uid,
            "etag": response.headers.get("etag", ""),
            "created": created,
            "link": f"/index.php/apps/calendar/object/{quote(uid, safe='')}",
        }

    async def deck_card_upsert(self, args: dict[str, Any]) -> dict[str, Any]:
        state = _require_type(args["state"], str, "state")
        stack_by_state = {"aktiv": 5, "wartet_extern": 6, "braucht_mensch": 7, "erledigt": 8}
        if state not in stack_by_state:
            raise AdapterError("invalid_arguments", "state is invalid")
        stack_id = stack_by_state[state]
        case_id = _require_type(args["case_id"], str, "case_id").strip()
        if not case_id or len(case_id) > 191 or _PATH_CONTROL_RE.search(case_id):
            raise AdapterError("invalid_arguments", "case_id is invalid")
        title = _require_type(args["title"], str, "title").strip()
        if not title or len(title) > 255:
            raise AdapterError("invalid_arguments", "title is invalid")
        order = 999
        description = _require_type(args.get("description", ""), str, "description")
        description = f"8020 case: {case_id}\n\n{description}".rstrip()
        due_at = args.get("due_at")
        if due_at is not None:
            _parse_datetime(due_at, "due_at")
        card_id = _optional_int(args, "card_id")
        base = f"/index.php/apps/deck/api/v1.0/boards/{DECK_BOARD_ID}/stacks/{stack_id}/cards"
        if card_id is None:
            payload = {
                "title": title, "type": "plain", "order": order,
                "description": description, "duedate": due_at,
                "labels": [], "users": [],
            }
            data = await self.nc.ocs("POST", base, json=payload, response_type="json")
            created = True
        else:
            payload = {
                "title": title, "type": "plain", "owner": self.actor_uid,
                "description": description, "order": order,
                "duedate": due_at, "archived": state == "erledigt",
            }
            payload["done"] = state == "erledigt"
            data = await self.nc.ocs("PUT", f"{base}/{card_id}", json=payload, response_type="json")
            created = False
        data = _response_data(data)
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise AdapterError("deck_parity_error", "Deck returned an incompatible card response", status_code=502)
        return {"card": data, "created": created, "link": f"/index.php/apps/deck/card/{data['id']}"}

    async def notify(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = _require_type(args["kind"], str, "kind")
        if kind not in {"completion", "failure", "attention"}:
            raise AdapterError("invalid_arguments", "kind is invalid")
        subject = _require_type(args["subject"], str, "subject").strip()
        if not subject or len(subject) > 255:
            raise AdapterError("invalid_arguments", "subject is invalid")
        message = _require_type(args["message"], str, "message")
        link = _require_type(args.get("native_target", ""), str, "native_target")
        if link and (not link.startswith("/") or link.startswith("//") or _PATH_CONTROL_RE.search(link)):
            raise AdapterError("invalid_arguments", "link must be a local Nextcloud path")
        notification_link = link
        if link:
            nextcloud_url = os.environ.get("NEXTCLOUD_URL", "").rstrip("/")
            if not nextcloud_url.startswith(("https://", "http://")):
                raise AdapterError(
                    "adapter_not_configured",
                    "Nextcloud URL is unavailable",
                    status_code=503,
                )
            # AppAPI's notifier performs a second parse pass after the 8020
            # notifier.  Supplying an absolute native URL keeps that pass from
            # replacing a valid absolute link with an invalid relative one.
            notification_link = nextcloud_url + link
        notification_id = await self.nc.notifications.create(
            subject,
            message=message,
            link=notification_link,
        )
        return {"notification_id": notification_id, "created": True}


async def create_actor_adapter(actor_uid: str) -> NextcloudSemanticAdapter:
    """Construct the nc_py_api client and bind the already-authenticated actor."""
    try:
        from nc_py_api import AsyncNextcloudApp
    except ImportError as exc:  # pragma: no cover - image dependency failure
        raise AdapterError("adapter_unavailable", "nc_py_api is unavailable", status_code=503) from exc
    nc = AsyncNextcloudApp()
    adapter = NextcloudSemanticAdapter(nc, actor_uid)
    try:
        await nc.set_user(actor_uid)
        # AppAPI keeps a cookie-backed PHP session in addition to signing each
        # request with the impersonated user.  Materialize that user through
        # the canonical identity endpoint before using APIs such as
        # Notifications; otherwise a fresh ExApp session can retain AppAPI's
        # internal ``nextcloud`` bootstrap identity for the first write.
        identity = await nc.ocs("GET", "/ocs/v1.php/cloud/user")
        if not isinstance(identity, dict) or identity.get("id") != actor_uid:
            raise AdapterError(
                "actor_binding_failed",
                "Nextcloud did not bind the authenticated actor",
                status_code=503,
            )
    except Exception:
        await adapter.close()
        raise
    return adapter
