from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from starlette.requests import Request


EXAPP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EXAPP_ROOT))

from ex_app.lib import main  # noqa: E402
from ex_app.lib.nextcloud_adapter import (  # noqa: E402
    AdapterError,
    MAIL_DRAFT_VERSION,
    NextcloudSemanticAdapter,
    OPERATIONS,
    PRIVATE_OPERATIONS,
    _validate_register_csv,
    create_actor_adapter,
)
from plugins.nextcloud_8020 import schemas  # noqa: E402


def make_request(
    body: object | None = None,
    *,
    headers: dict[str, str] | None = None,
    username: str | None = None,
    method: str = "POST",
    path: str = "/internal/nextcloud/nc_file_find",
) -> Request:
    raw = json.dumps(body if body is not None else {}).encode()
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in (headers or {}).items()
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("agent_backend", 23000),
    }
    if username is not None:
        scope["username"] = username
    delivered = False

    async def receive():
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope, receive)


@dataclass
class Info:
    permissions: str = "RGDNVWCK"
    content_length: int = 6
    content_type: str = "text/plain"
    fileid: int = 42


class Node:
    def __init__(self, path="/8020/example.txt", file_id="42", content=b"abcdef", is_dir=False):
        self.user_path = path
        self.full_path = f"files/georg{path}"
        self.file_id = file_id
        self.etag = '"etag-1"'
        self.name = path.rsplit("/", 1)[-1]
        self.is_dir = is_dir
        self.info = Info(content_length=len(content))
        self.content = content


class FakeFiles:
    def __init__(self):
        self.nodes = {
            "42": Node(),
            "/8020/example.txt": Node(),
            "/8020": Node(path="/8020", file_id="10", is_dir=True),
            "/8020/Buchhaltung": Node(path="/8020/Buchhaltung", file_id="11", is_dir=True),
            "/8020/Buchhaltung/2026": Node(path="/8020/Buchhaltung/2026", file_id="12", is_dir=True),
            "/8020/Buchhaltung/2026/Belege": Node(path="/8020/Buchhaltung/2026/Belege", file_id="13", is_dir=True),
            "/8020/Vorgänge": Node(path="/8020/Vorgänge", file_id="14", is_dir=True),
            "/8020/Vorgänge/2026": Node(path="/8020/Vorgänge/2026", file_id="15", is_dir=True),
            "/8020/Vorgänge/2026/V-20260710-A7K3": Node(path="/8020/Vorgänge/2026/V-20260710-A7K3", file_id="16", is_dir=True),
            "/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente": Node(path="/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente", file_id="17", is_dir=True),
        }
        self.find_calls = []

    async def by_id(self, file_id):
        return self.nodes.get(str(file_id))

    async def by_path(self, path):
        return self.nodes.get(path)

    async def listdir(self, path, depth=1, exclude_self=True):
        return list(self.nodes.values())

    async def find(self, request, path):
        self.find_calls.append((request, path))
        return list(self.nodes.values())

    async def download(self, node):
        return node.content


class FakeApps:
    async def is_enabled(self, app_id):
        return True


class DavResponse:
    def __init__(self, status_code=201, etag='"new-etag"', payload=None, content=b""):
        self.status_code = status_code
        self.headers = {"etag": etag}
        self.payload = payload
        self.content = content

    def json(self):
        if self.payload is None:
            raise ValueError("response has no JSON payload")
        return self.payload


class FakeDav:
    def __init__(self):
        self.calls = []
        self.response = DavResponse()

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET" and path.startswith("calendars/"):
            return DavResponse(404)
        return self.response


class FakeSession:
    def __init__(self):
        self.adapter_dav = FakeDav()
        self.adapter = self
        self.calls = []

    @property
    def user(self):
        async def current_user():
            return "georg"

        return current_user()

    def init_adapter_dav(self):
        return None

    def init_adapter(self):
        return None

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET" and "/ocs/v2.php/apps/mail/message/" in path and "/attachment/" in path:
            return DavResponse(200, content=b"native-mail-attachment")
        if method == "POST" and "/api/mailboxes/" in path and path.endswith("/sync"):
            payload = self._owner.draft_payload
            attachments = [
                {"id": str(index), "fileName": item["fileName"].rsplit("/", 1)[-1]}
                for index, item in enumerate(payload.get("attachments", []), start=1)
            ]
            return DavResponse(200, payload={"newMessages": [{
                "databaseId": 72,
                "dateInt": self._owner.draft_updated_at,
                "subject": payload["subject"],
                "to": payload["to"],
                "flags": {"draft": True, "hasAttachments": bool(attachments)},
                "attachments": attachments,
            }]})
        if method == "POST" and "/api/messages/" in path and "/attachment/" in path:
            target = kwargs["json"]["targetPath"] + "/VIN-Anna-Becker.png"
            self._owner.files.nodes[target] = Node(path=target, file_id="99", content=b"png")
        return DavResponse(200)


class FakeNotifications:
    def __init__(self):
        self.calls = []

    async def create(self, subject, message="", link=""):
        self.calls.append((subject, message, link))
        return "notification-1"


class FakeNC:
    def __init__(self):
        self.files = FakeFiles()
        self.apps = FakeApps()
        self.notifications = FakeNotifications()
        self._session = FakeSession()
        self._session._owner = self
        self.ocs_calls = []
        self.draft_id = 71
        self.draft_updated_at = 1234567890
        self.draft_payload = {}

    async def ocs(self, method, path, **kwargs):
        self.ocs_calls.append((method, path, kwargs))
        if path == "/ocs/v2.php/apps/mail/account/list":
            return [{"id": 1}]
        if path == "/ocs/v2.php/apps/mail/ocs/mailboxes":
            return [{"databaseId": 2, "specialRole": "drafts", "specialUse": ["drafts"]}]
        if path.endswith("/messages"):
            return [{"databaseId": 9, "messageId": "<stable@example.test>"}]
        if path.startswith("/ocs/v2.php/apps/mail/message/"):
            return {
                "databaseId": 9,
                "messageId": "<stable@example.test>",
                "subject": "Fixture",
            }
        if path.startswith("/index.php/apps/mail/api/drafts"):
            if path == "/index.php/apps/mail/api/drafts":
                self.draft_payload = kwargs["json"]
            return {"status": "success", "data": {
                "id": self.draft_id,
                "type": "draft",
                "updatedAt": self.draft_updated_at,
            }}
        if "/apps/deck/api/" in path:
            return {"id": 88, "title": "Card"}
        return []


class SchemaParityTests(unittest.TestCase):
    def test_adapter_operations_match_committed_plugin_schemas_exactly(self):
        schema_by_operation = {
            "nc_file_find": schemas.NC_FILE_FIND,
            "nc_file_read": schemas.NC_FILE_READ,
            "nc_file_write": schemas.NC_FILE_WRITE,
            "nc_file_move": schemas.NC_FILE_MOVE,
            "nc_mail_find": schemas.NC_MAIL_FIND,
            "nc_mail_get": schemas.NC_MAIL_GET,
            "nc_mail_attachment_save": schemas.NC_MAIL_ATTACHMENT_SAVE,
            "nc_mail_draft": schemas.NC_MAIL_DRAFT,
            "nc_contact_upsert": schemas.NC_CONTACT_UPSERT,
            "nc_calendar_upsert": schemas.NC_CALENDAR_UPSERT,
            "nc_deck_card_upsert": schemas.NC_DECK_CARD_UPSERT,
            "nc_notify": schemas.NC_NOTIFY,
        }
        self.assertEqual(set(OPERATIONS), set(schema_by_operation))
        self.assertEqual(set(PRIVATE_OPERATIONS), {"nc_offer_pdf_write"})
        for name, schema in schema_by_operation.items():
            parameters = schema["parameters"]
            self.assertFalse(parameters["additionalProperties"])
            self.assertEqual(OPERATIONS[name].allowed, frozenset(parameters["properties"]))
            self.assertEqual(OPERATIONS[name].required, frozenset(parameters.get("required", [])))


class RegisterCsvGuardTests(unittest.TestCase):
    HEADER = "beleg_id;richtung;quelle_typ;quelle_id;datei_id;datei_hash;belegnummer;belegdatum;faellig_am;partner;betrag_netto;steuersatz;steuerbetrag;betrag_brutto;waehrung;verarbeitung;zahlungsstatus;hinweis;korrigiert_von;korrigiert_am;aktualisiert_am"

    def test_accepts_exact_register_width(self):
        row = ";".join(["x"] * 21)
        _validate_register_csv("/8020/Buchhaltung/2026/belege.csv", self.HEADER + "\n" + row + "\n")

    def test_rejects_short_and_long_register_rows(self):
        for width in (20, 22):
            with self.subTest(width=width), self.assertRaisesRegex(AdapterError, "exact 21-column"):
                _validate_register_csv(
                    "/8020/Buchhaltung/2026/belege.csv",
                    self.HEADER + "\n" + ";".join(["x"] * width) + "\n",
                )

    def test_non_register_writes_are_unchanged(self):
        _validate_register_csv("/8020/notes.csv", "anything")


class RouteSecurityTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def files_event_payload(
        *,
        uid="georg",
        event_class=r"OCP\Files\Events\Node\NodeCreatedEvent",
        path="/georg/files/8020/Eingang/rechnung.pdf",
        file_id=42,
    ):
        return {
            "event": {
                "class": event_class,
                "node": {"id": file_id, "path": path},
            },
            "user": {"uid": uid, "displayName": "Georg Hans"},
            "time": 1_783_779_000,
            "authentication": [],
        }

    @staticmethod
    def files_event_adapter(*, etag='"etag-1"', path="8020/Eingang/rechnung.pdf"):
        node = Node(path=path, file_id="42")
        node.etag = etag
        adapter = Mock()
        adapter.nc = Mock()
        adapter.nc.files = Mock()
        adapter.nc.files.by_id = AsyncMock(return_value=node)
        return adapter

    async def test_source_forwarder_uses_timestamped_hmac_and_stable_delivery_id(self):
        response = Mock(status_code=202)
        response.json.return_value = {"status": "accepted"}
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = response
        with (
            patch.object(main, "_source_webhook_secret", return_value="secret"),
            patch.object(
                main,
                "_source_webhook_url",
                return_value="http://hermes:8644/webhooks/nextcloud-8020",
            ),
            patch.object(main.time, "time", return_value=1_783_778_900),
            patch.object(main.httpx, "AsyncClient", return_value=client),
        ):
            status, payload = await main._forward_source_event(
                event_type="mail",
                source={"kind": "nextcloud_mail_message", "message_uri": "source"},
                delivery_id="stable-delivery",
            )
        self.assertEqual((status, payload), (202, {"status": "accepted"}))
        call = client.post.await_args
        body = call.kwargs["content"]
        headers = call.kwargs["headers"]
        expected = hmac.new(
            b"secret", headers["x-webhook-timestamp"].encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        self.assertEqual(headers["x-webhook-signature-v2"], expected)
        self.assertEqual(headers["x-request-id"], "stable-delivery")
        self.assertNotIn(b"actor", body)

    async def test_service_token_is_required_before_trusted_actor(self):
        request = make_request(
            {"path": "/8020"},
            headers={"authorization": "Bearer wrong", "x-hermes-actor-id": "nc:georg"},
        )
        with patch.object(main, "_nextcloud_internal_token", return_value="secret"):
            response = await main.internal_nextcloud("nc_file_find", request)
        self.assertEqual(response.status_code, 401)
        self.assertNotIn(b"secret", response.body)

    async def test_authenticated_route_binds_actor_and_passes_naked_arguments(self):
        adapter = AsyncMock()
        adapter.dispatch.return_value = {"files": []}
        request = make_request(
            {"path": "/8020"},
            headers={"authorization": "Bearer secret", "x-hermes-actor-id": "nc:georg"},
        )
        with (
            patch.object(main, "_nextcloud_internal_token", return_value="secret"),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)) as factory,
        ):
            response = await main.internal_nextcloud("nc_file_find", request)
        self.assertEqual(response.status_code, 200)
        factory.assert_awaited_once_with("georg")
        adapter.dispatch.assert_awaited_once_with("nc_file_find", {"path": "/8020"})
        adapter.close.assert_awaited_once_with()

    async def test_authenticated_route_closes_adapter_after_operation_error(self):
        adapter = AsyncMock()
        adapter.dispatch.side_effect = RuntimeError("upstream failed")
        request = make_request(
            {"path": "/8020"},
            headers={"authorization": "Bearer secret", "x-hermes-actor-id": "nc:georg"},
        )
        with (
            patch.object(main, "_nextcloud_internal_token", return_value="secret"),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)),
        ):
            response = await main.internal_nextcloud("nc_file_find", request)
        self.assertEqual(response.status_code, 502)
        adapter.close.assert_awaited_once_with()

    async def test_capabilities_are_exact_booleans_and_use_server_probe_actor(self):
        adapter = AsyncMock()
        adapter.capabilities.return_value = {
            "capabilities": {
                "files": {"available": True, "version": None},
                "mail": {"available": True, "version": MAIL_DRAFT_VERSION},
                "mail_draft": {"available": True, "version": MAIL_DRAFT_VERSION},
                "contacts": {"available": False, "version": None},
                "calendar": {"available": True, "version": None},
                "deck": {"available": True, "version": "1.17.4"},
                "notifications": {"available": True, "version": None},
            }
        }
        request = make_request(
            method="GET", path="/internal/nextcloud/capabilities",
            headers={"authorization": "Bearer secret"},
        )
        with (
            patch.object(main, "_nextcloud_internal_token", return_value="secret"),
            patch.dict("os.environ", {"NEXTCLOUD_8020_CAPABILITY_USER": "georg"}),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)) as factory,
        ):
            response = await main.internal_nextcloud_capabilities(request)
        payload = json.loads(response.body)
        factory.assert_awaited_once_with("georg")
        self.assertEqual(payload["capabilities"]["mail_read"], True)
        self.assertEqual(payload["capabilities"]["contacts"], False)
        self.assertIs(type(payload["capabilities"]["files"]), bool)
        adapter.close.assert_awaited_once_with()

    async def test_mail_event_requires_appapi_actor_and_forwards_only_normalized_source(self):
        message_uri = "https://georghans.de/ocs/v2.php/apps/mail/message/42"
        payload = {
            "message_uri": message_uri,
            "event_reference": "nextcloud-mail:new-message:v1:"
            + hashlib.sha256(message_uri.encode()).hexdigest(),
        }
        missing = await main.mail_new_message_event(make_request(payload))
        self.assertEqual(missing.status_code, 401)
        forward = AsyncMock(return_value=(202, {"status": "accepted"}))
        adapter = AsyncMock()
        adapter.inbox_message_id.return_value = "<stable@example.test>"
        with (
            patch.dict("os.environ", {"NEXTCLOUD_URL": "https://georghans.de"}),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)) as factory,
            patch.object(main, "_forward_source_event", forward),
        ):
            accepted = await main.mail_new_message_event(
                make_request(payload, username="georg")
            )
        body = json.loads(accepted.body)
        self.assertEqual(accepted.status_code, 202)
        self.assertTrue(body["accepted"])
        factory.assert_awaited_once_with("georg")
        adapter.inbox_message_id.assert_awaited_once_with(42)
        forward.assert_awaited_once_with(
            event_type="mail",
            source={
                "kind": "nextcloud_mail_message",
                "message_uri": message_uri,
                "event_reference": payload["event_reference"],
            },
            delivery_id=main._mail_delivery_id(42),
        )

        invalid = dict(payload, event_reference=payload["event_reference"][:-1] + "0")
        with patch.dict("os.environ", {"NEXTCLOUD_URL": "https://georghans.de"}):
            rejected = await main.mail_new_message_event(
                make_request(invalid, username="georg")
            )
        self.assertEqual(rejected.status_code, 400)

    async def test_mail_event_ignores_exact_sent_row_without_forwarding(self):
        message_uri = "https://georghans.de/ocs/v2.php/apps/mail/message/59"
        payload = {
            "message_uri": message_uri,
            "event_reference": "nextcloud-mail:new-message:v1:"
            + hashlib.sha256(message_uri.encode()).hexdigest(),
        }
        adapter = AsyncMock()
        adapter.inbox_message_id.return_value = None
        forward = AsyncMock()
        with (
            patch.dict("os.environ", {"NEXTCLOUD_URL": "https://georghans.de"}),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)) as factory,
            patch.object(main, "_forward_source_event", forward),
        ):
            response = await main.mail_new_message_event(
                make_request(payload, username="georg")
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.body)["status"], "ignored_non_inbox")
        factory.assert_awaited_once_with("georg")
        self.assertEqual(adapter.inbox_message_id.await_count, 4)
        forward.assert_not_awaited()

    async def test_mail_event_retries_native_cache_race_before_forwarding(self):
        message_uri = "https://georghans.de/ocs/v2.php/apps/mail/message/62"
        payload = {
            "message_uri": message_uri,
            "event_reference": "nextcloud-mail:new-message:v1:"
            + hashlib.sha256(message_uri.encode()).hexdigest(),
        }
        adapter = AsyncMock()
        adapter.inbox_message_id.side_effect = [
            AdapterError("source_not_found", "not yet", status_code=404),
            None,
            "<stable@example.test>",
        ]
        forward = AsyncMock(return_value=(202, {"status": "accepted"}))
        with (
            patch.dict("os.environ", {"NEXTCLOUD_URL": "https://georghans.de"}),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)),
            patch.object(main.asyncio, "sleep", AsyncMock()),
            patch.object(main, "_forward_source_event", forward),
        ):
            response = await main.mail_new_message_event(
                make_request(payload, username="georg")
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(adapter.inbox_message_id.await_count, 3)
        forward.assert_awaited_once()

    async def test_sent_mail_event_requires_owner_and_forwards_stable_reference(self):
        message_id = "<offer-42@example.test>"
        state = "\0".join(("7", "122", message_id))
        payload = {
            "account_id": "7",
            "local_message_id": "122",
            "message_id": message_id,
            "subject": "Ihr Angebot V-20260710-A7K3",
            "event_reference": "nextcloud-mail:message-sent:v1:"
            + hashlib.sha256(state.encode()).hexdigest(),
        }
        owner_env = {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}
        with patch.dict("os.environ", owner_env):
            missing = await main.mail_message_sent_event(make_request(payload))
            wrong = await main.mail_message_sent_event(
                make_request(payload, username="other")
            )
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(wrong.status_code, 403)

        forward = AsyncMock(return_value=(202, {"status": "accepted"}))
        adapter = AsyncMock()
        adapter.sent_message_ref.side_effect = [None, "mail:123"]
        with (
            patch.dict("os.environ", owner_env),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)),
            patch.object(main.asyncio, "sleep", AsyncMock()),
            patch.object(main, "_forward_source_event", forward),
        ):
            accepted = await main.mail_message_sent_event(
                make_request(payload, username="georg")
            )
        body = json.loads(accepted.body)
        self.assertEqual(accepted.status_code, 202)
        self.assertTrue(body["accepted"])
        self.assertEqual(adapter.sent_message_ref.await_count, 2)
        delivery_id = main._mail_sent_delivery_id(message_id)
        self.assertEqual(body["delivery_id"], delivery_id)
        forward.assert_awaited_once_with(
            event_type="mail",
            source={
                "kind": "nextcloud_mail_sent",
                "account_id": "7",
                "local_message_id": "122",
                "message_ref": "mail:123",
                "message_id": message_id,
                "subject": "Ihr Angebot V-20260710-A7K3",
                "event_reference": payload["event_reference"],
            },
            delivery_id=delivery_id,
        )

    async def test_sent_mail_event_rejects_tampering_and_reports_duplicate(self):
        message_id = "<clarification-7@example.test>"
        state = "\0".join(("7", "119", message_id))
        payload = {
            "account_id": "7",
            "local_message_id": "119",
            "message_id": message_id,
            "subject": "Rückfrage",
            "event_reference": "nextcloud-mail:message-sent:v1:"
            + hashlib.sha256(state.encode()).hexdigest(),
        }
        owner_env = {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}
        forged = dict(payload, subject="Rückfrage\nInjected")
        with patch.dict("os.environ", owner_env):
            rejected = await main.mail_message_sent_event(
                make_request(forged, username="georg")
            )
        self.assertEqual(rejected.status_code, 400)

        forward = AsyncMock(return_value=(200, {"status": "duplicate"}))
        adapter = AsyncMock()
        adapter.sent_message_ref.return_value = "mail:124"
        with (
            patch.dict("os.environ", owner_env),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)),
            patch.object(main, "_forward_source_event", forward),
        ):
            duplicate = await main.mail_message_sent_event(
                make_request(payload, username="georg")
            )
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(json.loads(duplicate.body)["status"], "duplicate")

    async def test_files_event_rejects_forged_uid_and_unconfigured_or_wrong_owner(self):
        payload = self.files_event_payload(uid="mallory")
        with patch.dict("os.environ", {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}):
            forged = await main.files_source_event(
                make_request(payload, username="georg", path="/events/files")
            )
        self.assertEqual(forged.status_code, 403)

        with patch.dict("os.environ", {}, clear=True):
            unconfigured = await main.files_source_event(
                make_request(self.files_event_payload(), username="georg", path="/events/files")
            )
        self.assertEqual(unconfigured.status_code, 503)

        with patch.dict("os.environ", {"NEXTCLOUD_8020_AUTOMATION_OWNER": "admin"}):
            wrong_owner = await main.files_source_event(
                make_request(self.files_event_payload(), username="georg", path="/events/files")
            )
        self.assertEqual(wrong_owner.status_code, 403)

    async def test_files_event_rejects_oversized_and_open_schema_payloads(self):
        owner = {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}
        oversized = self.files_event_payload()
        oversized["authentication"] = {"padding": "x" * main._FILES_EVENT_MAX_BYTES}
        open_schema = self.files_event_payload()
        open_schema["actor"] = "nc:mallory"
        with patch.dict("os.environ", owner):
            too_large = await main.files_source_event(
                make_request(oversized, username="georg", path="/events/files")
            )
            extra_field = await main.files_source_event(
                make_request(open_schema, username="georg", path="/events/files")
            )
        self.assertEqual(too_large.status_code, 400)
        self.assertEqual(extra_field.status_code, 400)

    async def test_files_event_rejects_class_path_traversal_and_stale_reference(self):
        owner = {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}
        with patch.dict("os.environ", owner):
            wrong_class = await main.files_source_event(
                make_request(
                    self.files_event_payload(
                        event_class=r"OCP\Files\Events\Node\NodeDeletedEvent"
                    ),
                    username="georg",
                    path="/events/files",
                )
            )
            traversal = await main.files_source_event(
                make_request(
                    self.files_event_payload(
                        path="/georg/files/8020/Eingang/../Unternehmen.md"
                    ),
                    username="georg",
                    path="/events/files",
                )
            )
        self.assertEqual(wrong_class.status_code, 400)
        self.assertEqual(traversal.status_code, 403)

        stale = self.files_event_adapter(path="8020/Eingang/andere.pdf")
        with (
            patch.dict("os.environ", owner),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=stale)),
        ):
            response = await main.files_source_event(
                make_request(self.files_event_payload(), username="georg", path="/events/files")
            )
        self.assertEqual(response.status_code, 409)

    async def test_files_event_refetches_actor_file_and_normalizes_without_actor_or_content(self):
        adapter = self.files_event_adapter()
        forward = AsyncMock(return_value=(202, {"status": "accepted"}))
        with (
            patch.dict("os.environ", {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)) as factory,
            patch.object(main, "_forward_source_event", forward),
        ):
            response = await main.files_source_event(
                make_request(self.files_event_payload(), username="georg", path="/events/files")
            )
        self.assertEqual(response.status_code, 202)
        factory.assert_awaited_once_with("georg")
        adapter.nc.files.by_id.assert_awaited_once_with(42)
        call = forward.await_args.kwargs
        self.assertEqual(call["event_type"], "files")
        self.assertEqual(
            call["source"],
            {
                "kind": "nextcloud_file",
                "file_id": "42",
                "path": "/8020/Eingang/rechnung.pdf",
                "etag": '"etag-1"',
            },
        )
        serialized = json.dumps(call["source"])
        self.assertNotIn("actor", serialized)
        self.assertNotIn("content", serialized)

    async def test_files_event_accepts_native_webhook_script_scheduling(self):
        adapter = self.files_event_adapter()
        with (
            patch.dict("os.environ", {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}),
            patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)),
            patch.object(
                main, "_forward_source_event",
                AsyncMock(return_value=(200, {"status": "ignored", "reason": "script"})),
            ),
        ):
            response = await main.files_source_event(
                make_request(self.files_event_payload(), username="georg", path="/events/files")
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(json.loads(response.body)["status"], "scheduled")

    async def test_files_delivery_is_same_for_created_written_state_and_changes_with_etag(self):
        owner = {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}
        delivery_ids = []
        for event_class, etag in (
            (r"OCP\Files\Events\Node\NodeCreatedEvent", '"etag-1"'),
            (r"OCP\Files\Events\Node\NodeWrittenEvent", '"etag-1"'),
            (r"OCP\Files\Events\Node\NodeWrittenEvent", '"etag-2"'),
        ):
            adapter = self.files_event_adapter(etag=etag)
            forward = AsyncMock(return_value=(202, {"status": "accepted"}))
            with (
                patch.dict("os.environ", owner),
                patch.object(main, "create_actor_adapter", AsyncMock(return_value=adapter)),
                patch.object(main, "_forward_source_event", forward),
            ):
                response = await main.files_source_event(
                    make_request(
                        self.files_event_payload(event_class=event_class),
                        username="georg",
                        path="/events/files",
                    )
                )
            self.assertEqual(response.status_code, 202)
            delivery_ids.append(forward.await_args.kwargs["delivery_id"])
        self.assertEqual(delivery_ids[0], delivery_ids[1])
        self.assertNotEqual(delivery_ids[1], delivery_ids[2])


class ActorAdapterFactoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_materializes_and_verifies_actor_identity(self):
        nc = Mock()
        nc._session = None
        nc.set_user = AsyncMock()
        nc.ocs = AsyncMock(return_value={"id": "georg"})

        fake_module = Mock(AsyncNextcloudApp=Mock(return_value=nc))
        with patch.dict(sys.modules, {"nc_py_api": fake_module}):
            adapter = await create_actor_adapter("georg")

        nc.set_user.assert_awaited_once_with("georg")
        nc.ocs.assert_awaited_once_with("GET", "/ocs/v1.php/cloud/user")
        self.assertEqual(adapter.actor_uid, "georg")

    async def test_rejects_identity_mismatch(self):
        nc = Mock()
        nc._session = None
        nc.set_user = AsyncMock()
        nc.ocs = AsyncMock(return_value={"id": "nextcloud"})

        fake_module = Mock(AsyncNextcloudApp=Mock(return_value=nc))
        with patch.dict(sys.modules, {"nc_py_api": fake_module}):
            with self.assertRaisesRegex(AdapterError, "did not bind"):
                await create_actor_adapter("georg")


class ResourceOperationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.nc = FakeNC()
        self.adapter = NextcloudSemanticAdapter(self.nc, "georg")

    async def test_close_releases_both_nc_py_api_http_pools(self):
        app = Mock()
        app._session = Mock(adapter=AsyncMock(), adapter_dav=AsyncMock())
        adapter = NextcloudSemanticAdapter(app, "georg")
        await adapter.close()
        app._session.adapter.close.assert_awaited_once_with()
        app._session.adapter_dav.close.assert_awaited_once_with()

    async def test_file_find_resolves_an_exact_file_path_instead_of_listing_below_it(self):
        result = await self.adapter.dispatch(
            "nc_file_find", {"path": "/8020/example.txt"}
        )
        self.assertEqual(len(result["files"]), 1)
        self.assertEqual(result["files"][0]["file_id"], "42")
        self.assertEqual(result["files"][0]["path"], "/8020/example.txt")

    async def test_file_find_returns_empty_for_missing_exact_path_without_listing_it(self):
        self.nc.files.listdir = AsyncMock(side_effect=AssertionError("missing paths must not be listed"))
        result = await self.adapter.dispatch(
            "nc_file_find", {"path": "/8020/does-not-exist.md"}
        )
        self.assertEqual(result, {"files": []})
        self.nc.files.listdir.assert_not_awaited()

    async def test_source_helper_checks_exact_native_id_only_in_inbox(self):
        self.nc.ocs = AsyncMock(side_effect=[
            {"id": 9, "messageId": "<stable@example.test>"},
            [{"id": 1}],
            [
                {"databaseId": 2, "specialRole": "drafts", "specialUse": ["drafts"]},
                {"databaseId": 1, "specialRole": "inbox", "specialUse": ["inbox"]},
                {"databaseId": 3, "specialRole": "sent", "specialUse": ["sent"]},
            ],
            [{"databaseId": 9}, {"databaseId": 8}],
        ])
        self.assertEqual(
            await self.adapter.inbox_message_id(9), "<stable@example.test>"
        )
        self.assertEqual(
            self.nc.ocs.await_args_list[-1].args,
            ("GET", "/ocs/v2.php/apps/mail/ocs/mailboxes/1/messages"),
        )

        self.nc.ocs = AsyncMock(side_effect=[
            {"id": 59, "messageId": "<sent@example.test>"},
            [{"id": 1}],
            [{"databaseId": 1, "specialRole": "inbox", "specialUse": ["inbox"]}],
            [{"databaseId": 58}],
        ])
        self.assertIsNone(await self.adapter.inbox_message_id(59))

    async def test_source_helper_synchronizes_and_resolves_exact_sent_message(self):
        self.nc.draft_payload = {
            "subject": "Sent fixture",
            "to": [{"email": "recipient@example.test"}],
            "attachments": [],
        }
        self.nc.ocs = AsyncMock(side_effect=[
            [
                {"databaseId": 5, "specialRole": "drafts", "specialUse": ["drafts"]},
                {"databaseId": 6, "specialRole": "sent", "specialUse": ["sent"]},
            ],
            [
                {"databaseId": 82, "messageId": "<other@example.test>"},
                {"databaseId": 83, "messageId": "<sent@example.test>"},
            ],
        ])

        self.assertEqual(
            await self.adapter.sent_message_ref(1, "<sent@example.test>"),
            "mail:83",
        )
        method, path, _ = self.nc._session.calls[-1]
        self.assertEqual(
            (method, path),
            ("POST", "/index.php/apps/mail/api/mailboxes/6/sync"),
        )
        self.assertEqual(
            self.nc.ocs.await_args_list[-1].args,
            ("GET", "/ocs/v2.php/apps/mail/ocs/mailboxes/6/messages"),
        )

    async def test_file_read_honors_max_bytes_and_file_write_is_conditional(self):
        read = await self.adapter.dispatch("nc_file_read", {"file_id": "42", "max_bytes": 3})
        self.assertEqual(base64.b64decode(read["content_base64"]), b"abc")
        self.assertEqual(read["content_text"], "abc")
        self.assertTrue(read["truncated"])
        await self.adapter.dispatch(
            "nc_file_write",
            {
                "path": "/8020/example.txt", "content": "new", "if_match": '"etag-1"',
                "content_type": "text/plain",
            },
        )
        method, path, kwargs = self.nc._session.adapter_dav.calls[-1]
        self.assertEqual((method, path), ("PUT", "files/georg/8020/example.txt"))
        self.assertEqual(kwargs["headers"]["If-Match"], '"etag-1"')

    async def test_mail_get_hashes_streamed_attachment_bytes_without_ocs_json_decode(self):
        result = await self.adapter.dispatch(
            "nc_mail_get",
            {
                "message_ref": "mail:9",
                "include_body": False,
                "include_thread": False,
                "include_source": False,
                "attachment_id": "1.2",
            },
        )

        self.assertEqual(result["attachment"], {
            "id": "1.2",
            "size": len(b"native-mail-attachment"),
            "sha256": hashlib.sha256(b"native-mail-attachment").hexdigest(),
        })
        method, path, kwargs = self.nc._session.calls[-1]
        self.assertEqual(method, "GET")
        self.assertEqual(path, "/ocs/v2.php/apps/mail/message/9/attachment/1.2")
        self.assertEqual(kwargs["headers"]["Accept"], "application/octet-stream")

    async def test_file_move_preserves_file_id_and_mail_saves_one_attachment(self):
        target = "/8020/Buchhaltung/2026/Belege/example.txt"

        async def move_file(*_args, **_kwargs):
            node = self.nc.files.nodes.pop("/8020/example.txt")
            node.user_path = target
            node.full_path = "files/georg" + target
            self.nc.files.nodes[target] = node
            return DavResponse(201)

        self.adapter._dav_request = AsyncMock(side_effect=move_file)
        with patch.dict("os.environ", {"NEXTCLOUD_URL": "https://nextcloud.test"}):
            moved = await self.adapter.dispatch(
                "nc_file_move",
                {"file_id": "42", "target_path": target, "if_match": '"etag-1"'},
            )
        self.assertTrue(moved["moved"])
        self.assertEqual(moved["file"]["file_id"], "42")

        saved = await self.adapter.dispatch(
            "nc_mail_attachment_save",
            {
                "message_ref": "mail:9",
                "attachment_id": "1.2",
                "target_directory": "/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente",
                "filename": "VIN-Anna-Becker.png",
            },
        )
        self.assertTrue(saved["created"])
        self.assertEqual(saved["file"]["file_id"], "99")
        self.assertRegex(saved["file"]["sha256"], r"^[0-9a-f]{64}$")
        method, path, kwargs = self.nc._session.calls[-1]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/index.php/apps/mail/api/messages/9/attachment/1.2")
        self.assertEqual(kwargs["json"], {"targetPath": "/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente"})

    async def test_mail_attachment_save_materializes_only_canonical_document_folder(self):
        target_directory = "/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente"
        self.nc.files.nodes.pop(target_directory)

        async def create_parents(path, user):
            self.assertEqual(path, target_directory + "/.attachment-target")
            self.assertEqual(user, "georg")
            self.nc.files.nodes[target_directory] = Node(
                path=target_directory,
                file_id="17",
                is_dir=True,
            )

        self.adapter._ensure_parent_directories = AsyncMock(side_effect=create_parents)
        saved = await self.adapter.dispatch(
            "nc_mail_attachment_save",
            {
                "message_ref": "mail:9",
                "attachment_id": "1.2",
                "target_directory": target_directory,
                "filename": "VIN-Anna-Becker.png",
            },
        )
        self.assertTrue(saved["created"])
        self.adapter._ensure_parent_directories.assert_awaited_once()

    async def test_unknown_file_write_fields_and_unconditional_write_fail_closed(self):
        with self.assertRaises(AdapterError):
            await self.adapter.dispatch("nc_file_write", {"path": "/8020/x", "content": "x", "url": "https://evil"})
        with self.assertRaises(AdapterError):
            await self.adapter.dispatch("nc_file_write", {"path": "/8020/x", "content": "x"})

    async def test_renderer_private_pdf_write_is_canonical_binary_and_idempotent(self):
        path = "/8020/Vorgänge/2026/V-20260710-A7K3/Dokumente/Angebot-V-20260710-A7K3.pdf"
        pdf = b"%PDF-1.7\nfixture\n%%EOF\n"
        digest = hashlib.sha256(pdf).hexdigest()
        encoded = base64.b64encode(pdf).decode("ascii")

        async def write_file(_method, dav_path, *, content, headers):
            self.assertEqual(dav_path, "files/georg" + path)
            self.assertEqual(content, pdf)
            self.assertEqual(headers["Content-Type"], "application/pdf")
            node = Node(path=path, file_id="8020", content=pdf)
            self.nc.files.nodes[path] = node
            self.nc.files.nodes["8020"] = node
            return DavResponse(201)

        self.adapter._dav_request = AsyncMock(side_effect=write_file)
        first = await self.adapter.dispatch(
            "nc_offer_pdf_write",
            {"path": path, "content_base64": encoded, "sha256": digest},
        )
        replay = await self.adapter.dispatch(
            "nc_offer_pdf_write",
            {"path": path, "content_base64": encoded, "sha256": digest},
        )
        self.assertEqual(first["status"], "created")
        self.assertEqual(replay["status"], "unchanged")
        self.assertEqual(first["file"]["sha256"], digest)
        self.adapter._dav_request.assert_awaited_once()

        with self.assertRaises(AdapterError):
            await self.adapter.dispatch(
                "nc_offer_pdf_write",
                {"path": "/8020/not-canonical.pdf", "content_base64": encoded, "sha256": digest},
            )

    async def test_draft_is_version_pinned_uses_cloud_file_and_syncs_without_send(self):
        result = await self.adapter.dispatch(
            "nc_mail_draft",
            {
                "account_id": 1, "subject": "Antwort", "body_plain": "Text",
                "to": [{"name": "Kunde", "email": "kunde@example.test"}],
                "attachment_file_ids": ["42"],
            },
        )
        self.assertEqual(result["draft_id"], 72)
        self.assertEqual(result["local_draft_id"], 71)
        self.assertTrue(result["synced_to_mailbox"])
        method, path, kwargs = next(
            call for call in self.nc.ocs_calls
            if call[1] == "/index.php/apps/mail/api/drafts"
        )
        self.assertEqual((method, path), ("POST", "/index.php/apps/mail/api/drafts"))
        self.assertEqual(kwargs["json"]["attachments"], [{"type": "cloud", "fileName": "/8020/example.txt"}])
        self.assertTrue(kwargs["json"]["isHtml"])
        self.assertEqual(kwargs["json"]["bodyPlain"], "Text")
        self.assertEqual(kwargs["json"]["bodyHtml"], "<div>Text</div>")
        self.assertEqual(kwargs["json"]["editorBody"], "<div>Text</div>")
        self.assertNotIn("send", path)
        method, path, _kwargs = next(
            call for call in self.nc.ocs_calls
            if call[1] == "/index.php/apps/mail/api/drafts/move/71"
        )
        self.assertEqual((method, path), ("POST", "/index.php/apps/mail/api/drafts/move/71"))
        self.assertNotIn("send", path)

    async def test_draft_update_uses_previous_native_message_id(self):
        result = await self.adapter.dispatch(
            "nc_mail_draft",
            {
                "draft_id": 70,
                "account_id": 1,
                "subject": "Antwort",
                "body_plain": "Aktualisiert",
                "to": [{"name": "Kunde", "email": "kunde@example.test"}],
            },
        )
        self.assertFalse(result["created"])
        method, path, kwargs = next(
            call for call in self.nc.ocs_calls
            if call[1] == "/index.php/apps/mail/api/drafts"
        )
        self.assertEqual(method, "POST")
        self.assertEqual(kwargs["json"]["draftId"], 70)

    async def test_draft_html_escapes_plain_text_and_preserves_line_breaks(self):
        await self.adapter.dispatch(
            "nc_mail_draft",
            {
                "account_id": 1,
                "subject": "Antwort",
                "body_plain": "A & B\n<keine Tags>",
                "to": [{"name": "Kunde", "email": "kunde@example.test"}],
            },
        )
        _method, _path, kwargs = next(
            call for call in self.nc.ocs_calls
            if call[1] == "/index.php/apps/mail/api/drafts"
        )
        self.assertEqual(
            kwargs["json"]["bodyHtml"],
            "<div>A &amp; B<br>\n&lt;keine Tags&gt;</div>",
        )

    async def test_calendar_has_no_attendee_surface_and_deck_is_fixed_to_configured_stack(self):
        await self.adapter.dispatch(
            "nc_calendar_upsert",
            {
                "uid": "followup-1", "summary": "Follow-up",
                "start": "2026-07-12T10:00:00+00:00", "end": "2026-07-12T10:30:00+00:00",
            },
        )
        calendar_body = self.nc._session.adapter_dav.calls[-1][2]["data"]
        self.assertNotIn("ATTENDEE", calendar_body)
        await self.adapter.dispatch(
            "nc_deck_card_upsert",
            {"case_id": "CASE-1", "title": "Angebot", "state": "braucht_mensch"},
        )
        method, path, _kwargs = self.nc.ocs_calls[-1]
        self.assertEqual(method, "POST")
        self.assertIn("/boards/2/stacks/7/cards", path)

    async def test_calendar_replay_preserves_existing_owner_version(self):
        existing = (
            b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n"
            b"UID:followup-1\r\nSUMMARY:Owner edit\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )

        async def existing_calendar(method, path, **kwargs):
            self.nc._session.adapter_dav.calls.append((method, path, kwargs))
            return DavResponse(200, etag='"owner-etag"', content=existing)

        self.nc._session.adapter_dav.request = existing_calendar
        result = await self.adapter.dispatch(
            "nc_calendar_upsert",
            {
                "uid": "followup-1", "summary": "Generated follow-up",
                "start": "2026-07-12T10:00:00+00:00",
                "end": "2026-07-12T10:30:00+00:00",
            },
        )
        self.assertFalse(result["created"])
        self.assertTrue(result["preserved_owner_version"])
        self.assertEqual(result["etag"], '"owner-etag"')
        self.assertEqual(len(self.nc._session.adapter_dav.calls), 1)

    async def test_notification_accepts_only_local_native_target(self):
        with patch.dict(os.environ, {"NEXTCLOUD_URL": "https://cloud.example.test/"}):
            result = await self.adapter.dispatch(
                "nc_notify",
                {"kind": "completion", "subject": "Fertig", "message": "Erstellt", "native_target": "/index.php/f/42"},
            )
        self.assertEqual(result["notification_id"], "notification-1")
        self.assertEqual(
            self.nc.notifications.calls[-1],
            ("Fertig", "Erstellt", "https://cloud.example.test/index.php/f/42"),
        )
        with self.assertRaises(AdapterError):
            await self.adapter.dispatch(
                "nc_notify",
                {"kind": "completion", "subject": "Fertig", "message": "X", "native_target": "https://evil.test"},
            )


if __name__ == "__main__":
    unittest.main()
