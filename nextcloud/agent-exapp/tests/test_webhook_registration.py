from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from ex_app.lib import main


class FakeNextcloud:
    def __init__(self, listeners=None):
        self.listeners = listeners or []
        self.calls = []

    async def ocs(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET":
            return self.listeners
        return {"id": 123}


class WebhookRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_lifecycle_routes_precede_proxy_catch_all(self):
        paths = [getattr(route, "path", None) for route in main.APP.router.routes]
        catch_all = paths.index("/{path:path}")
        for lifecycle_path in ("/heartbeat", "/init", "/enabled"):
            self.assertEqual(1, paths.count(lifecycle_path))
            self.assertLess(paths.index(lifecycle_path), catch_all)

    async def test_creates_app_owned_native_file_hooks(self):
        nc = FakeNextcloud()
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}):
            await main._reconcile_files_webhooks(nc)

        creates = [call for call in nc.calls if call[0] == "POST"]
        self.assertEqual(2, len(creates))
        self.assertEqual(set(main._FILES_WEBHOOK_EVENTS), {call[2]["json"]["event"] for call in creates})
        for _, path, kwargs in creates:
            self.assertEqual("/ocs/v2.php/apps/webhook_listeners/api/v1/webhooks", path)
            self.assertEqual("/events/files", kwargs["json"]["uri"])
            self.assertEqual("georg", kwargs["json"]["userIdFilter"])
            self.assertEqual(
                {"event.node.path": r"/^\/georg\/files\/8020\/Eingang\//"},
                kwargs["json"]["eventFilter"],
            )

    async def test_exact_existing_hooks_make_reconciliation_idempotent(self):
        event_filter = {"event.node.path": r"/^\/georg\/files\/8020\/Eingang\//"}
        listeners = [
            {
                "id": index,
                "appId": main.APP_ID,
                "httpMethod": "POST",
                "uri": "/events/files",
                "event": event,
                "eventFilter": event_filter,
                "userIdFilter": "georg",
            }
            for index, event in enumerate(main._FILES_WEBHOOK_EVENTS, start=1)
        ]
        nc = FakeNextcloud(listeners)
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}):
            await main._reconcile_files_webhooks(nc)
        self.assertEqual(["GET"], [call[0] for call in nc.calls])

    async def test_removes_duplicate_with_ocs_string_id(self):
        event_filter = {"event.node.path": r"/^\/georg\/files\/8020\/Eingang\//"}
        event = main._FILES_WEBHOOK_EVENTS[0]
        row = {
            "appId": main.APP_ID,
            "httpMethod": "POST",
            "uri": "/events/files",
            "event": event,
            "eventFilter": event_filter,
            "userIdFilter": "georg",
        }
        nc = FakeNextcloud([
            {**row, "id": "1"},
            {**row, "id": "2"},
            {
                **row,
                "id": "3",
                "event": main._FILES_WEBHOOK_EVENTS[1],
            },
        ])
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}):
            await main._reconcile_files_webhooks(nc)
        deletes = [call for call in nc.calls if call[0] == "DELETE"]
        self.assertEqual(1, len(deletes))
        self.assertTrue(deletes[0][1].endswith("/2"))

    async def test_rejects_missing_or_invalid_owner(self):
        nc = FakeNextcloud()
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "bad/user"}):
            with self.assertRaises(RuntimeError):
                await main._reconcile_files_webhooks(nc)
        self.assertEqual([], nc.calls)


if __name__ == "__main__":
    unittest.main()
